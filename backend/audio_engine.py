"""Audio engine: multi-character edge-tts voices, episode timeline, lip-sync envelopes,
copyright-free BGM (user tracks with pitch/tempo variation or procedural synth) with auto-ducking,
and OP/ED theme song merging.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from scipy import signal
from scipy.io import wavfile

from common import AUDIO_SR, FPS, aac_args, ffmpeg_bin, has_video_stream, media_duration, run_ffmpeg, x264_args
from episode_schema import estimate_line_seconds, is_narrator

log = logging.getLogger("anime.audio")

SCENE_LEAD = 0.6
SCENE_TAIL = 0.7
MIN_SCENE = 2.5
DUCK_DB = -12.0


# ======================================================================================
# Generic audio IO
# ======================================================================================
def load_audio(path: str | Path, sr: int = AUDIO_SR, filters: Optional[str] = None) -> np.ndarray:
    """Decode any audio/video file to mono float32 via FFmpeg."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn"]
    if filters:
        cmd += ["-af", filters]
    cmd += ["-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError(f"Could not decode audio {path}: {proc.stderr.decode('utf-8', 'replace')[-800:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def write_wav(path: str | Path, samples: np.ndarray, sr: int = AUDIO_SR) -> None:
    data = np.clip(samples, -1.0, 1.0)
    wavfile.write(str(path), sr, (data * 32767).astype(np.int16))


def db_to_gain(db: float) -> float:
    return float(10 ** (db / 20.0))


def rms_normalize(x: np.ndarray, target_db: float = -20.0) -> np.ndarray:
    rms = float(np.sqrt(np.mean(np.square(x)) + 1e-12))
    if rms < 1e-5:
        return x
    return x * (db_to_gain(target_db) / rms)


def soft_limit(x: np.ndarray, ceiling_db: float = -1.0) -> np.ndarray:
    c = db_to_gain(ceiling_db)
    peak = float(np.max(np.abs(x)) + 1e-9)
    if peak <= c:
        return x
    # tanh limiter only above 70% of the ceiling, linear below
    knee = 0.7 * c
    out = x.copy()
    over = np.abs(out) > knee
    out[over] = np.sign(out[over]) * (knee + (c - knee) * np.tanh((np.abs(out[over]) - knee) / (c - knee)))
    return out


# ======================================================================================
# Voices: edge-tts (online neural voices) with Piper (offline, unlimited) as the backup engine
# ======================================================================================
class EdgeUnavailable(RuntimeError):
    """The free online voice service refused or dropped requests; switch the episode to Piper."""


PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
PIPER_POOLS = {
    ("hi", "m"): ["hi_IN-pratham-medium", "hi_IN-rohan-medium"],
    ("hi", "f"): ["hi_IN-priyamvada-medium"],
    ("en", "m"): ["en_US-ryan-high", "en_US-joe-medium", "en_US-john-medium", "en_US-bryce-medium", "en_US-norman-medium"],
    ("en", "f"): ["en_US-lessac-high", "en_US-amy-medium", "en_US-kristin-medium", "en_US-hfc_female-medium"],
}
FEMALE_VOICE_NAMES = ("aria", "jenny", "ana", "emma", "sonia", "nanami", "swara", "ava", "michelle", "libby")
DEFAULT_PIPER_DIR = Path(__file__).resolve().parent / "models" / "piper"


class VoiceSynth:
    def __init__(self, cache_dir: str | Path, allow_fallback: bool = False, engine: Optional[str] = None):
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.allow_fallback = allow_fallback
        self._last_call = 0.0
        # auto: online voices first; at the first refusal the whole episode is redone with Piper (consistent voices)
        self.engine = (engine or os.environ.get("TTS_ENGINE") or "auto").lower()
        self.piper_dir = Path(os.environ.get("PIPER_DIR") or DEFAULT_PIPER_DIR)
        self._piper_models: Dict[str, Any] = {}
        self._piper_assign: Dict[str, tuple] = {}

    # ------------------------------------------------------------------ Piper (offline)
    def _piper_model(self, name: str):
        if name in self._piper_models:
            return self._piper_models[name]
        import urllib.request
        from piper import PiperVoice  # type: ignore

        self.piper_dir.mkdir(parents=True, exist_ok=True)
        lang, rest = name.split("-", 1)
        speaker, quality = rest.rsplit("-", 1)
        for ext in (".onnx", ".onnx.json"):
            dst = self.piper_dir / f"{name}{ext}"
            if not dst.exists():
                url = f"{PIPER_BASE}/{lang.split('_')[0]}/{lang}/{speaker}/{quality}/{name}{ext}"
                log.info("Downloading Piper voice %s", url)
                tmp = dst.with_suffix(dst.suffix + ".part")
                for attempt in range(4):
                    try:
                        urllib.request.urlretrieve(url, tmp)
                        break
                    except Exception:  # noqa: BLE001
                        if attempt == 3:
                            raise
                        time.sleep(5 * (attempt + 1))
                tmp.replace(dst)
        model = PiperVoice.load(str(self.piper_dir / f"{name}.onnx"))
        self._piper_models[name] = model
        return model

    def _piper_voice_for(self, voice: str, pitch: str, text: str) -> tuple:
        """Map an edge voice (+pitch) to a Piper model; different characters get different models/pitches."""
        key = f"{voice}|{pitch}"
        if key not in self._piper_assign:
            lang = "hi" if voice.lower().startswith("hi-") or re.search(r"[\u0900-\u097F]", text) else "en"
            gender = "f" if any(n in voice.lower() for n in FEMALE_VOICE_NAMES) else "m"
            pool = PIPER_POOLS[(lang, gender)]
            used = sum(1 for v in self._piper_assign.values() if v[2] == (lang, gender))
            m = re.match(r"\s*([+-]?\d+)", pitch or "0")
            hz = int(m.group(1)) if m else 0
            factor = max(0.82, min(1.22, 1.0 + hz / 200.0))
            self._piper_assign[key] = (pool[used % len(pool)], factor, (lang, gender))
            log.info("Piper voice for %s: %s (pitch x%.2f)", key, pool[used % len(pool)], factor)
        return self._piper_assign[key]

    def _synth_piper(self, text: str, voice: str, rate: str, pitch: str) -> np.ndarray:
        from piper import SynthesisConfig  # type: ignore

        model_name, factor, _ = self._piper_voice_for(voice, pitch, text)
        model = self._piper_model(model_name)
        m = re.match(r"\s*([+-]?\d+)", rate or "0")
        pct = int(m.group(1)) if m else 0
        length_scale = max(0.5, min(2.0, 1.0 / max(0.3, 1.0 + pct / 100.0)))
        chunks = list(model.synthesize(text, syn_config=SynthesisConfig(length_scale=length_scale, sentence_silence=0.15)))
        if not chunks:
            raise RuntimeError("Piper produced no audio")
        sr = chunks[0].sample_rate
        x = np.concatenate([c.audio_float_array.astype(np.float32) for c in chunks])
        g = math.gcd(int(sr), AUDIO_SR)
        x = signal.resample_poly(x, AUDIO_SR // g, int(sr) // g).astype(np.float32)
        if abs(factor - 1.0) > 0.01:  # pitch shift, duration kept
            proc = subprocess.run(
                [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(AUDIO_SR), "-ac", "1",
                 "-i", "pipe:0", "-af", f"asetrate={int(AUDIO_SR * factor)},aresample={AUDIO_SR},atempo={1 / factor:.5f}",
                 "-f", "f32le", "pipe:1"], input=x.tobytes(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if proc.returncode == 0 and proc.stdout:
                x = np.frombuffer(proc.stdout, dtype=np.float32).copy()
        return x

    @staticmethod
    def _fmt(value: str, unit: str) -> str:
        v = (value or f"+0{unit}").strip()
        if not v.endswith(unit):
            v = v.rstrip("%Hz") + unit
        if v[0] not in "+-":
            v = "+" + v
        return v

    async def _synth_async(self, text: str, voice: str, rate: str, pitch: str, volume: str):
        import edge_tts  # type: ignore

        kwargs = dict(rate=self._fmt(rate, "%"), pitch=self._fmt(pitch, "Hz"), volume=self._fmt(volume, "%"))
        if self.engine == "auto":  # fail fast: a hanging online service should not delay the offline switch
            kwargs.update(connect_timeout=8, receive_timeout=20, max_retries=0)
        try:
            comm = edge_tts.Communicate(text, voice, boundary="WordBoundary", **kwargs)
        except TypeError:  # older edge-tts versions
            comm = edge_tts.Communicate(text, voice, **kwargs)
        audio = bytearray()
        words: List[Dict[str, Any]] = []
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append({"start": chunk["offset"] / 1e7, "end": (chunk["offset"] + chunk["duration"]) / 1e7,
                              "text": chunk["text"]})
        if not audio:
            raise RuntimeError("edge-tts returned no audio")
        return bytes(audio), words

    def synthesize(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz", volume: str = "+0%") -> Dict[str, Any]:
        if self.engine == "piper":
            model_name, factor, _ = self._piper_voice_for(voice, pitch, text)
            key = hashlib.sha1(f"piper|{model_name}|{factor:.3f}|{rate}|{text}".encode()).hexdigest()[:20]
        else:
            key = hashlib.sha1(f"{voice}|{rate}|{pitch}|{volume}|{text}".encode()).hexdigest()[:20]
        wav_path = self.cache / f"{key}.wav"
        meta_path = self.cache / f"{key}.json"
        if wav_path.exists() and meta_path.exists():
            for f in (wav_path, meta_path):
                os.utime(f)  # mark as used, so CI keeps only this episode's lines in its cache
            return json.loads(meta_path.read_text())
        if self.engine == "piper":
            samples = self._trim_silence(self._synth_piper(text, voice, rate, pitch))
            words = self._estimate_words(text, len(samples) / AUDIO_SR)
            write_wav(wav_path, samples)
            meta = {"path": str(wav_path), "duration": len(samples) / AUDIO_SR, "words": words}
            meta_path.write_text(json.dumps(meta))
            return meta
        auto = self.engine == "auto"
        last_err: Optional[Exception] = None
        samples = None
        words: List[Dict[str, Any]] = []
        # candidates: the requested voice, a Hindi voice for Devanagari text, then the text without emoji/symbols
        clean = re.sub(r"[^\w\s\u0900-\u097F.,!?;:'\"()\-\u0964\u0965]", " ", text)
        clean = re.sub(r"\s+", " ", clean).strip()
        cands = [(voice, text)]
        if re.search(r"[\u0900-\u097F]", text) and not voice.lower().startswith("hi-"):
            cands.append(("hi-IN-MadhurNeural", text))
        hv = cands[-1][0]
        if clean and clean != text:
            cands.append((hv, clean))
        no_audio_only = True
        for cand_voice, cand_text in cands:
            for attempt in range(2 if auto else 8):
                try:
                    gap = time.time() - self._last_call  # be gentle with the free service (avoids rate limiting)
                    if gap < 0.6:
                        time.sleep(0.6 - gap)
                    self._last_call = time.time()
                    mp3, words = asyncio.run(self._synth_async(cand_text, cand_voice, rate, pitch, volume))
                    samples = self._decode_mp3(mp3)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    no_audio = "no audio" in str(exc).lower() or "without sending any audio" in str(exc).lower()
                    no_audio_only = no_audio_only and no_audio
                    if no_audio and attempt >= 1:
                        break  # this voice cannot say this text; try the next candidate
                    wait = min(60, 3 * 2 ** attempt)  # 3, 6, 12, 24, 48, 60, 60 s: rides out short outages
                    log.warning("TTS attempt %d failed for voice %s: %s (retry in %ss)", attempt + 1, cand_voice, exc, wait)
                    time.sleep(wait)
            if samples is not None:
                if (cand_voice, cand_text) != (voice, text):
                    log.warning("TTS used %s for line: %s", cand_voice, text[:60])
                break
        if samples is None:
            if auto:
                raise EdgeUnavailable(f"online voice failed: {last_err}")
            if self.allow_fallback:
                log.error("Using synthetic babble fallback for line: %s", text[:60])
                samples, words = self._babble(text, rate), []
            elif no_audio_only:
                # one unspeakable line should not kill a whole episode: keep its subtitle with a silent gap
                log.error("No voice could speak this line, leaving it silent: %s", text[:80])
                samples, words = np.zeros(int(estimate_line_seconds(text, rate) * AUDIO_SR), np.float32), []
            else:
                raise RuntimeError(f"edge-tts failed after retries (network?): {last_err}")
        samples = self._trim_silence(samples)
        if not words:
            words = self._estimate_words(text, len(samples) / AUDIO_SR)
        write_wav(wav_path, samples)
        meta = {"path": str(wav_path), "duration": len(samples) / AUDIO_SR, "words": words}
        meta_path.write_text(json.dumps(meta))
        return meta

    @staticmethod
    def _decode_mp3(mp3: bytes) -> np.ndarray:
        """Decode edge-tts MP3 bytes through an FFmpeg pipe (no temp files, no ffprobe needed)."""
        proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-f", "mp3", "-i", "pipe:0",
                               "-ac", "1", "-ar", str(AUDIO_SR), "-f", "f32le", "pipe:1"],
                              input=mp3, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode == 0 and proc.stdout:
            return np.frombuffer(proc.stdout, dtype=np.float32).copy()
        from pydub import AudioSegment  # type: ignore  # fallback decoder

        AudioSegment.converter = ffmpeg_bin()
        seg = AudioSegment.from_file(io.BytesIO(mp3), format="mp3").set_channels(1).set_frame_rate(AUDIO_SR)
        return np.array(seg.get_array_of_samples(), dtype=np.float32) / float(1 << (8 * seg.sample_width - 1))

    @staticmethod
    def _trim_silence(x: np.ndarray, thresh_db: float = -45) -> np.ndarray:
        if len(x) == 0:
            return x
        thr = db_to_gain(thresh_db)
        idx = np.where(np.abs(x) > thr)[0]
        if len(idx) == 0:
            return x
        s = max(0, idx[0] - int(0.03 * AUDIO_SR))
        e = min(len(x), idx[-1] + int(0.08 * AUDIO_SR))
        return x[s:e]

    @staticmethod
    def _estimate_words(text: str, duration: float) -> List[Dict[str, Any]]:
        tokens = text.split()
        if not tokens:
            return []
        weights = np.array([max(1, len(t)) for t in tokens], np.float64)
        bounds = np.concatenate([[0], np.cumsum(weights)]) / weights.sum() * duration
        return [{"start": float(bounds[i]), "end": float(bounds[i + 1]), "text": t} for i, t in enumerate(tokens)]

    @staticmethod
    def _babble(text: str, rate: str) -> np.ndarray:
        """Offline placeholder: syllable-like formant bursts (only with --allow-tts-fallback)."""
        dur = max(0.5, estimate_line_seconds(text, rate) - 0.3)
        n = int(dur * AUDIO_SR)
        t = np.arange(n) / AUDIO_SR
        syll = 4.5
        env = np.clip(np.sin(2 * np.pi * syll * t) * 1.3, 0, 1) ** 0.6
        f0 = 170 + 25 * np.sin(2 * np.pi * 0.7 * t)
        phase = 2 * np.pi * np.cumsum(f0) / AUDIO_SR
        voice = sum(np.sin(phase * k) / k for k in range(1, 8))
        b, a = signal.butter(2, [500 / (AUDIO_SR / 2), 2500 / (AUDIO_SR / 2)], "band")
        return (signal.lfilter(b, a, voice) * env * 0.4).astype(np.float32)


# ======================================================================================
# Timeline + lip-sync
# ======================================================================================
def frame_rms(samples: np.ndarray, sr: int = AUDIO_SR, fps: int = FPS) -> np.ndarray:
    hop = sr // fps
    n = int(math.ceil(len(samples) / hop))
    pad = np.zeros(n * hop, np.float32)
    pad[:len(samples)] = samples
    frames = pad.reshape(n, hop)
    return np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)


def mouth_states(samples: np.ndarray) -> List[int]:
    """RMS energy per frame -> 0 closed / 1 half-open / 2 wide-open with hysteresis."""
    rms = frame_rms(samples)
    if len(rms) == 0:
        return []
    ref = float(np.percentile(rms, 92)) + 1e-6
    level = np.clip(rms / ref, 0, 1.5)
    level = signal.lfilter([0.6, 0.4], [1.0], level)
    states: List[int] = []
    cur, hold = 0, 0
    for v in level:
        target = 0 if v < 0.16 else (1 if v < 0.55 else 2)
        if target != cur and hold <= 0:
            cur, hold = target, 2
        hold -= 1
        states.append(cur)
    if states:
        states[-1] = 0
    return states


def build_timeline(episode: Dict[str, Any], synth: VoiceSynth) -> Dict[str, Any]:
    """Synthesize every line and lay out scenes; durations are frame-quantized for exact A/V sync."""
    scenes_out = []
    cursor_frames = 0
    total_lines = sum(len(s["lines"]) for s in episode["scenes"])
    done = 0
    for sc in episode["scenes"]:
        t = SCENE_LEAD
        lines_out = []
        for ln in sc["lines"]:
            done += 1
            cfg = episode["narrator"] if is_narrator(ln["char"]) else episode["characters"].get(ln["char"], {})
            voice = ln.get("voice") or cfg.get("voice")
            entry: Dict[str, Any] = {**ln, "start": t}
            if ln["dialogue"]:
                meta = synth.synthesize(ln["dialogue"], voice, ln.get("rate") or cfg.get("rate", "+0%"),
                                        ln.get("pitch") or cfg.get("pitch", "+0Hz"), cfg.get("volume", "+0%"))
                samples = load_audio(meta["path"])
                entry.update(wav=meta["path"], duration=meta["duration"], words=meta["words"],
                             mouth=mouth_states(samples), voice=voice)
                t += meta["duration"]
            else:
                entry.update(wav=None, duration=0.0, words=[], mouth=[], voice=voice)
            entry["end"] = t
            t += ln["pause"]
            lines_out.append(entry)
            if done % 10 == 0 or done == total_lines:
                log.info("Voices synthesized: %d/%d", done, total_lines)
        dur = max(MIN_SCENE, t + SCENE_TAIL - ln["pause"] * 0.5)
        frames = int(math.ceil(dur * FPS))
        scenes_out.append({**sc, "lines": lines_out, "frames": frames, "duration": frames / FPS,
                           "start": cursor_frames / FPS})
        cursor_frames += frames
    return {"scenes": scenes_out, "total_frames": cursor_frames, "duration": cursor_frames / FPS}


def render_dialogue_track(timeline: Dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Return (dialogue samples, speech mask at 100 Hz control rate)."""
    total = int(math.ceil(timeline["duration"] * AUDIO_SR)) + AUDIO_SR
    out = np.zeros(total, np.float32)
    ctrl = np.zeros(int(timeline["duration"] * 100) + 200, np.float32)
    for sc in timeline["scenes"]:
        for ln in sc["lines"]:
            if not ln.get("wav"):
                continue
            s = load_audio(ln["wav"])
            st = int((sc["start"] + ln["start"]) * AUDIO_SR)
            e = min(total, st + len(s))
            out[st:e] += s[:e - st]
            c0 = max(0, int((sc["start"] + ln["start"] - 0.15) * 100))
            c1 = int((sc["start"] + ln["end"] + 0.05) * 100)
            ctrl[c0:c1] = 1.0
    return out[:int(math.ceil(timeline["duration"] * AUDIO_SR))], ctrl


def ducking_gain(ctrl: np.ndarray, n_samples: int, duck_db: float = DUCK_DB) -> np.ndarray:
    """Smooth attack/release envelope: -12 dB while speaking, restored in pauses."""
    env = np.zeros_like(ctrl)
    attack, release = 1 - math.exp(-1 / (0.12 * 100)), 1 - math.exp(-1 / (0.6 * 100))
    cur = 0.0
    for i, v in enumerate(ctrl):
        k = attack if v > cur else release
        cur += (v - cur) * k
        env[i] = cur
    gain_db = env * duck_db
    gain = np.power(10.0, gain_db / 20.0).astype(np.float32)
    x_ctrl = np.arange(len(gain)) / 100.0
    x = np.arange(n_samples) / AUDIO_SR
    return np.interp(x, x_ctrl, gain).astype(np.float32)


# ======================================================================================
# BGM
# ======================================================================================
def vary_track(path: str | Path, rng: random.Random) -> np.ndarray:
    """Decode a royalty-free track with a subtle pitch shift and tempo change (makes it unique)."""
    semitones = rng.choice([-1.0, -0.5, 0.5, 1.0])
    tempo = rng.uniform(0.95, 1.05)
    ratio = 2 ** (semitones / 12.0)
    atempo = max(0.5, min(2.0, tempo / ratio))
    filt = f"asetrate={int(AUDIO_SR * ratio)},aresample={AUDIO_SR},atempo={atempo:.4f}"
    log.info("BGM %s: pitch %+0.1f st, tempo x%.3f", Path(path).name, semitones, tempo)
    return rms_normalize(load_audio(path, filters=filt), -20)


def generate_procedural_bgm(duration: float, seed: int, mood: str = "dramatic") -> np.ndarray:
    """Copyright-free ambient pad + soft drums in a minor key, built from scratch."""
    rng = np.random.default_rng(seed)
    bpm = float(rng.choice([78, 84, 90]))
    beat = 60.0 / bpm
    bar = beat * 4
    root = float(rng.choice([110.0, 116.54, 123.47, 130.81]))  # A2, A#2, B2, C3
    prog = [0, 8, 3, 10] if rng.random() < 0.5 else [0, 5, 8, 7]  # i-VI-III-VII  /  i-iv-VI-V
    loop_bars = 8
    n = int(loop_bars * bar * AUDIO_SR)
    t = np.arange(n) / AUDIO_SR
    pad = np.zeros(n, np.float32)
    for bi in range(loop_bars):
        semis = prog[bi % len(prog)]
        s0, s1 = int(bi * bar * AUDIO_SR), int((bi + 1) * bar * AUDIO_SR)
        tt = t[s0:s1] - t[s0]
        env = np.minimum(1, tt / 0.8) * np.minimum(1, (bar - tt) / 0.6)
        chord = [semis, semis + 3, semis + 7, semis + 12]
        for k, st in enumerate(chord):
            f = root * 2 ** (st / 12)
            detune = 1 + 0.003 * (k - 1.5)
            wave = (np.sin(2 * np.pi * f * detune * tt) + 0.35 * np.sin(2 * np.pi * f * 2.002 * tt)
                    + 0.2 * signal.sawtooth(2 * np.pi * f * 0.5 * tt))
            pad[s0:s1] += (wave * env * 0.12).astype(np.float32)
        # arpeggio
        for step in range(8):
            a0 = s0 + int(step * beat / 2 * AUDIO_SR)
            a1 = min(s1, a0 + int(beat / 2 * AUDIO_SR))
            at = t[a0:a1] - t[a0]
            f = root * 2 * 2 ** (chord[step % 3 if step < 6 else 3] / 12)
            pad[a0:a1] += (np.sin(2 * np.pi * f * at) * np.exp(-at * 7) * 0.08).astype(np.float32)
    b, a = signal.butter(2, 3200 / (AUDIO_SR / 2))
    pad = signal.lfilter(b, a, pad).astype(np.float32)
    drums = np.zeros(n, np.float32)
    kick_len = int(0.25 * AUDIO_SR)
    kt = np.arange(kick_len) / AUDIO_SR
    kick = np.sin(2 * np.pi * (50 + 90 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 14)
    hat_len = int(0.05 * AUDIO_SR)
    hb, ha = signal.butter(2, 7000 / (AUDIO_SR / 2), "high")
    hat = signal.lfilter(hb, ha, rng.standard_normal(hat_len)) * np.exp(-np.arange(hat_len) / AUDIO_SR * 60)
    total_beats = int(loop_bars * 4)
    for bt in range(total_beats):
        pos = int(bt * beat * AUDIO_SR)
        if bt % 4 in (0, 2) or (mood == "dramatic" and bt % 8 == 7):
            e = min(n, pos + kick_len)
            drums[pos:e] += (kick[:e - pos] * 0.35).astype(np.float32)
        for half in (0, 0.5):
            hp = pos + int(half * beat * AUDIO_SR)
            e = min(n, hp + hat_len)
            if hp < n:
                drums[hp:e] += (hat[:e - hp] * (0.05 if half else 0.03)).astype(np.float32)
    loop = rms_normalize(pad + drums, -20)
    reps = int(math.ceil(duration * AUDIO_SR / n)) + 1
    return np.tile(loop, reps)[:int(duration * AUDIO_SR)]


def build_bgm_bed(bgm_paths: List[Path], duration: float, seed: int) -> np.ndarray:
    n = int(math.ceil(duration * AUDIO_SR))
    rng = random.Random(seed)
    tracks: List[np.ndarray] = []
    for p in bgm_paths:
        try:
            tracks.append(vary_track(p, rng))
        except Exception as exc:  # noqa: BLE001
            log.warning("Skipping BGM %s: %s", p, exc)
    if not tracks:
        log.info("No BGM uploaded: generating procedural copyright-free score")
        return generate_procedural_bgm(duration, seed)
    xf = int(3.0 * AUDIO_SR)
    tracks = [t for t in tracks if len(t) >= xf * 2 + AUDIO_SR]
    if not tracks:
        log.warning("Uploaded BGM tracks are too short (<7s); using procedural score")
        return generate_procedural_bgm(duration, seed)
    bed = np.zeros(n + xf, np.float32)
    pos, i = 0, 0
    fade_in = np.linspace(0, 1, xf, dtype=np.float32)
    while pos < n:
        tr = tracks[i % len(tracks)]
        i += 1
        if len(tr) < xf * 2:
            continue
        seg = tr.copy()
        if pos > 0:
            seg[:xf] *= fade_in
        seg[-xf:] *= fade_in[::-1]
        end = min(len(bed), pos + len(seg))
        bed[pos:end] += seg[:end - pos]
        pos = end - xf
        if i > 10000:
            break
    bed = bed[:n]
    fi, fo = int(2 * AUDIO_SR), int(3 * AUDIO_SR)
    bed[:fi] *= np.linspace(0, 1, min(fi, n), dtype=np.float32)
    bed[-fo:] *= np.linspace(1, 0, min(fo, n), dtype=np.float32)
    return bed


def mix_episode_audio(timeline: Dict[str, Any], bgm_paths: List[Path], bgm_volume_db: float, seed: int,
                      out_wav: str | Path) -> Path:
    dialogue, ctrl = render_dialogue_track(timeline)
    n = len(dialogue)
    bed = build_bgm_bed(bgm_paths, n / AUDIO_SR, seed)
    gain = ducking_gain(ctrl, n) * db_to_gain(bgm_volume_db + 20)  # bed is normalized to -20 dBFS RMS
    dialogue = rms_normalize(dialogue, -16) if np.any(dialogue) else dialogue
    mix = dialogue + bed[:n] * gain
    mix = soft_limit(mix, -1.0)
    write_wav(out_wav, mix)
    log.info("Episode audio mixed: %.1fs (BGM ducked %.0f dB under dialogue)", n / AUDIO_SR, DUCK_DB)
    return Path(out_wav)


# ======================================================================================
# OP / ED theme songs
# ======================================================================================
def theme_duration(song_path: str | Path, max_seconds: float) -> float:
    return min(media_duration(song_path), max_seconds)


def merge_theme_song(song_path: str | Path, out_path: str | Path, max_seconds: float,
                     overlay_png: Optional[str | Path] = None, visual_mp4: Optional[str | Path] = None,
                     overlay_start: float = 1.5, overlay_end: Optional[float] = None) -> Path:
    """Build an OP/ED segment with identical codec params to the episode.

    * song is a video (OP_Song.mp4): scale/pad to 1080p, overlay the title card PNG with fades.
    * song is audio-only: mux with a pre-rendered visual (video_renderer.render_theme_visual).
    """
    dur = theme_duration(song_path, max_seconds)
    fade_out = max(0.0, dur - 2.0)
    afilt = f"afade=t=in:d=0.5,afade=t=out:st={fade_out:.2f}:d=2,aresample={AUDIO_SR}"
    if has_video_stream(song_path):
        oe = overlay_end if overlay_end is not None else min(dur - 1.0, overlay_start + 7.0)
        vf = (f"[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,"
              f"fps={FPS},setsar=1,fade=t=in:d=0.5,fade=t=out:st={fade_out:.2f}:d=2[base]")
        inputs = ["-t", f"{dur:.3f}", "-i", str(song_path)]
        if overlay_png:
            inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(overlay_png)]
            vf += (f";[1:v]format=rgba,fade=t=in:st={overlay_start:.2f}:d=0.7:alpha=1,"
                   f"fade=t=out:st={max(overlay_start + 0.8, oe - 0.7):.2f}:d=0.7:alpha=1[ov];[base][ov]overlay=0:0:shortest=1[v]")
        else:
            vf += ";[base]null[v]"
        run_ffmpeg([*inputs, "-filter_complex", vf, "-map", "[v]", "-map", "0:a:0?", "-af", afilt,
                    *x264_args(), *aac_args(), "-t", f"{dur:.3f}", "-movflags", "+faststart", str(out_path)],
                   f"theme video {Path(song_path).name}")
    else:
        if not visual_mp4:
            raise ValueError("Audio-only theme song requires a rendered visual")
        run_ffmpeg(["-i", str(visual_mp4), "-i", str(song_path), "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-af", afilt, *aac_args(), "-t", f"{dur:.3f}", "-movflags", "+faststart",
                    str(out_path)], f"theme audio {Path(song_path).name}")
    return Path(out_path)


def mux_main(video_path: str | Path, audio_wav: str | Path, out_path: str | Path) -> Path:
    run_ffmpeg(["-i", str(video_path), "-i", str(audio_wav), "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", *aac_args(), "-shortest", "-movflags", "+faststart", str(out_path)], "mux main episode")
    return Path(out_path)


def silence_wav(path: str | Path, seconds: float) -> Path:
    write_wav(path, np.zeros(int(seconds * AUDIO_SR), np.float32))
    return Path(path)


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser(description="Generate a procedural copyright-free BGM loop")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="procedural_bgm.wav")
    a = ap.parse_args()
    write_wav(a.out, soft_limit(generate_procedural_bgm(a.seconds, a.seed) * 1.5))
    print(f"Wrote {a.out}")
