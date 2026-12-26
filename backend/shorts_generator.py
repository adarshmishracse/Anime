"""Automatic viral YouTube Shorts extractor (9:16, 1080x1920, 45-55 s).

Selects the 2-3 highest-action windows (scenes tagged fight / dramatic_zoom / speed_lines / camera_shake
or short_worthy), re-renders them clean (no letterbox, no burned subtitles) and composes vertical frames:
blurred zoomed background + sharp smart-cropped action following the speaker + hook banner +
word-by-word pop-up subtitles. Audio is cut from the final mixed episode track.
"""
from __future__ import annotations

import gc
import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import numpy as np

from common import (FPS, SHORT_H, SHORT_W, alpha_blend, close_video_pipe, open_video_pipe, pil_to_bgra,
                    render_text_rgba, slugify)
from video_renderer import AssetLibrary, RenderConfig, SceneRenderer

log = logging.getLogger("anime.shorts")

MIN_SHORT, MAX_SHORT, TARGET_SHORT = 45.0, 55.0, 50.0
HOOKS = [
    ("fight", "EPISODE CLIMAX 🔥"),
    ("dramatic_zoom", "WAIT FOR IT..."),
    ("speed_lines", "THIS GOT INTENSE ⚡"),
    ("aura_glow", "POWER AWAKENS ✨"),
    ("camera_shake", "HE DIDN'T SEE THIS COMING 😱"),
]
DEFAULT_HOOK = "YOU WON'T BELIEVE THIS 😱"


def _scene_tags(sc: Dict[str, Any]) -> set:
    tags = set(sc.get("actions", []))
    for ln in sc["lines"]:
        tags |= set(ln.get("actions", []))
    return tags


def _intensity(sc: Dict[str, Any]) -> float:
    excl = sum(ln["dialogue"].count("!") for ln in sc["lines"])
    return sc.get("short_score", 0) * 10 + excl + len(sc["lines"]) * 0.1


def select_windows(timeline: Dict[str, Any], count: Any = "auto") -> List[Dict[str, Any]]:
    scenes = timeline["scenes"]
    total = timeline["duration"]
    if count == "auto" or not str(count).isdigit():
        n_target = 3 if total >= 600 else 2
    else:
        n_target = max(0, min(3, int(count)))
    if n_target == 0 or total < 15:
        return []
    if total <= MAX_SHORT:
        idxs = list(range(len(scenes)))
        return [{"scenes": idxs, "start": 0.0, "duration": total, "hook": _hook(scenes, idxs), "score": 1}]
    order = sorted(range(len(scenes)), key=lambda i: (-_intensity(scenes[i]), i))
    used: set = set()
    windows: List[Dict[str, Any]] = []
    for seed in order:
        if len(windows) >= n_target:
            break
        if seed in used:
            continue
        lo = hi = seed
        dur = scenes[seed]["duration"]
        while dur < MIN_SHORT:
            prev_ok = lo - 1 >= 0 and (lo - 1) not in used
            next_ok = hi + 1 < len(scenes) and (hi + 1) not in used
            if prev_ok and dur + scenes[lo - 1]["duration"] <= MAX_SHORT:
                lo -= 1
                dur += scenes[lo]["duration"]
            elif next_ok and dur + scenes[hi + 1]["duration"] <= MAX_SHORT:
                hi += 1
                dur += scenes[hi]["duration"]
            elif next_ok:
                hi += 1
                dur += scenes[hi]["duration"]
            elif prev_ok:
                lo -= 1
                dur += scenes[lo]["duration"]
            else:
                break
        if dur < 20:
            continue
        idxs = list(range(lo, hi + 1))
        start = scenes[lo]["start"]
        if dur > MAX_SHORT and lo < seed:
            # keep the climax: start later inside the first scene instead of cutting the end
            excess = dur - TARGET_SHORT
            start += min(excess, scenes[lo]["duration"] - 1.0)
            dur -= min(excess, scenes[lo]["duration"] - 1.0)
        dur = min(dur, MAX_SHORT)
        used |= set(idxs)
        windows.append({"scenes": idxs, "start": start, "duration": dur, "hook": _hook(scenes, idxs),
                        "score": _intensity(scenes[seed])})
    windows.sort(key=lambda w: w["start"])
    return windows


def _hook(scenes: List[Dict[str, Any]], idxs: List[int]) -> str:
    tags = set()
    for i in idxs:
        tags |= _scene_tags(scenes[i])
    for tag, text in HOOKS:
        if tag in tags:
            return text
    return DEFAULT_HOOK


class _WordSprites:
    def __init__(self):
        self.cache: Dict[str, np.ndarray] = {}

    def get(self, word: str) -> np.ndarray:
        if word not in self.cache:
            emph = word.endswith(("!", "?")) or len(word.strip(".,!?")) >= 7 or word.isupper()
            fill = (255, 230, 40, 255) if emph else (255, 255, 255, 255)
            img = render_text_rgba(word.upper(), 118, fill=fill, stroke_width=11, shadow=6)
            spr = pil_to_bgra(img)
            if spr.shape[1] > 1000:
                s = 1000 / spr.shape[1]
                spr = cv2.resize(spr, (1000, max(1, int(spr.shape[0] * s))), interpolation=cv2.INTER_AREA)
            self.cache[word] = spr
        return self.cache[word]


def _banner(hook: str, episode: Dict[str, Any]) -> np.ndarray:
    W = SHORT_W
    text = pil_to_bgra(render_text_rgba(hook, 84, fill=(255, 255, 255, 255), stroke_width=8, max_width=980, shadow=4))
    th, tw = text.shape[:2]
    bh = th + 60
    banner = np.zeros((bh, W, 4), np.uint8)
    grad = np.linspace(1.0, 0.65, W, dtype=np.float32)[None, :]
    banner[..., 0] = (30 * grad).astype(np.uint8)
    banner[..., 1] = (20 * grad).astype(np.uint8)
    banner[..., 2] = (200 * grad).astype(np.uint8)
    banner[..., 3] = 225
    banner[:6, :, :3] = (40, 220, 255)
    banner[-6:, :, :3] = (40, 220, 255)
    alpha_blend_bgra(banner, text, (W - tw) // 2, 30)
    return banner


def alpha_blend_bgra(dst: np.ndarray, src: np.ndarray, x: int, y: int) -> None:
    h, w = src.shape[:2]
    H, W = dst.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1:
        return
    s = src[y0 - y:y1 - y, x0 - x:x1 - x]
    a = s[..., 3:4].astype(np.float32) / 255.0
    d = dst[y0:y1, x0:x1]
    d[..., :3] = (s[..., :3] * a + d[..., :3] * (1 - a)).astype(np.uint8)
    d[..., 3] = np.maximum(d[..., 3], s[..., 3])


def _collect_words(timeline: Dict[str, Any], window: Dict[str, Any]) -> List[Dict[str, Any]]:
    words = []
    w0, w1 = window["start"], window["start"] + window["duration"]
    for i in window["scenes"]:
        sc = timeline["scenes"][i]
        for ln in sc["lines"]:
            for wd in ln.get("words") or []:
                s = sc["start"] + ln["start"] + wd["start"]
                if w0 <= s < w1 - 0.1:
                    words.append({"t": s - w0, "end": sc["start"] + ln["start"] + wd["end"] - w0, "text": wd["text"]})
    words.sort(key=lambda w: w["t"])
    for k, w in enumerate(words):
        nxt = words[k + 1]["t"] if k + 1 < len(words) else w["end"] + 0.3
        w["hide"] = min(nxt, w["end"] + 0.35)
    return words


def render_short(window: Dict[str, Any], episode: Dict[str, Any], timeline: Dict[str, Any], assets: AssetLibrary,
                 main_audio_wav: str | Path, out_path: str | Path) -> Path:
    cfg = RenderConfig(letterbox=False, subtitles=False)
    W, H = SHORT_W, SHORT_H
    n_frames = int(round(window["duration"] * FPS))
    banner = _banner(window["hook"], episode)
    cta = pil_to_bgra(render_text_rgba(f"{episode['series']} - EP {episode['episode_number']}  |  FULL EPISODE ON CHANNEL",
                                       34, fill=(255, 255, 255, 255), stroke_width=4, max_width=1000))
    words = _collect_words(timeline, window)
    sprites = _WordSprites()
    proc = open_video_pipe(out_path, W, H, crf=20, audio_path=str(main_audio_wav), audio_offset=window["start"],
                           duration=window["duration"])
    fg_w, fg_h = 1440, 1080
    out_fg_h = int(SHORT_W * fg_h / fg_w)
    fg_y = (H - out_fg_h) // 2 - 40
    cx_smooth: Optional[float] = None
    f_out = 0
    skip = int(round((window["start"] - timeline["scenes"][window["scenes"][0]]["start"]) * FPS))
    wi = 0
    try:
        for si in window["scenes"]:
            sc = timeline["scenes"][si]
            r = SceneRenderer(episode, sc, assets, cfg)
            for frame in r.frames():
                if skip > 0:
                    skip -= 1
                    continue
                if f_out >= n_frames:
                    break
                t = f_out / FPS
                target_cx = r.speaker_screen_x if r.speaker_screen_x is not None else 960.0
                cx_smooth = target_cx if cx_smooth is None else cx_smooth + (target_cx - cx_smooth) * 0.08
                x0 = int(min(max(cx_smooth - fg_w / 2, 0), 1920 - fg_w))
                # blurred background (blur at low res for speed)
                small = cv2.resize(frame, (480, 270), interpolation=cv2.INTER_AREA)
                bw = int(270 * W / H)
                bx = int(min(max(cx_smooth / 4 - bw / 2, 0), 480 - bw))
                bg = cv2.GaussianBlur(small[:, bx:bx + bw], (0, 0), 5)
                out = cv2.resize(bg, (W, H), interpolation=cv2.INTER_LINEAR)
                out = (out.astype(np.float32) * 0.62).astype(np.uint8)
                fg = cv2.resize(frame[:, x0:x0 + fg_w], (W, out_fg_h), interpolation=cv2.INTER_AREA)
                out[fg_y:fg_y + out_fg_h] = fg
                out[fg_y - 6:fg_y] = 255
                out[fg_y + out_fg_h:fg_y + out_fg_h + 6] = 255
                bob = int(4 * math.sin(t * 4))
                alpha_blend(out, banner, 0, 150 + bob)
                alpha_blend(out, cta, (W - cta.shape[1]) // 2, H - 330)
                while wi + 1 < len(words) and words[wi + 1]["t"] <= t:
                    wi += 1
                if words and words[wi]["t"] <= t < words[wi]["hide"]:
                    age = t - words[wi]["t"]
                    if age < 0.08:
                        s = 0.6 + 0.58 * (age / 0.08)
                    elif age < 0.16:
                        s = 1.18 - 0.18 * ((age - 0.08) / 0.08)
                    else:
                        s = 1.0
                    spr = sprites.get(words[wi]["text"])
                    sw, sh = max(1, int(spr.shape[1] * s)), max(1, int(spr.shape[0] * s))
                    spr_s = cv2.resize(spr, (sw, sh), interpolation=cv2.INTER_LINEAR)
                    alpha_blend(out, spr_s, (W - sw) // 2, fg_y + out_fg_h + 120 - sh // 2)
                remain = window["duration"] - t
                if remain < 0.5:
                    out = (out.astype(np.float32) * max(remain / 0.5, 0)).astype(np.uint8)
                elif t < 0.25:
                    out = (out.astype(np.float32) * (t / 0.25)).astype(np.uint8)
                proc.stdin.write(out.tobytes())
                f_out += 1
            del r
            gc.collect()
            if f_out >= n_frames:
                break
    except BrokenPipeError:
        pass
    close_video_pipe(proc, f"short {Path(out_path).name}")
    return Path(out_path)


def write_short_meta(path: str | Path, window: Dict[str, Any], episode: Dict[str, Any], idx: int) -> Path:
    tag = slugify(episode["series"]).replace("_", "")
    text = (
        f"TITLE: {window['hook']} | {episode['series']} Ep {episode['episode_number']} #shorts\n\n"
        f"DESCRIPTION:\nClip {idx} from \"{episode['title']}\" (Episode {episode['episode_number']}).\n"
        f"Watch the full episode on the channel!\n\n#anime #animeshorts #shorts #{tag} #animeedit\n"
    )
    Path(path).write_text(text, encoding="utf-8")
    return Path(path)


def generate_shorts(episode: Dict[str, Any], timeline: Dict[str, Any], assets: AssetLibrary, main_audio_wav: str | Path,
                    out_dir: str | Path) -> List[Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    windows = select_windows(timeline, episode["settings"].get("shorts_count", "auto"))
    if not windows:
        log.info("Episode too short for Shorts; skipping")
        return []
    base = f"EP{episode['episode_number']:02d}_{slugify(episode['title'], 40)}"
    outputs: List[Path] = []
    for i, w in enumerate(windows, 1):
        out = out_dir / f"{base}_Short{i}.mp4"
        log.info("Short %d/%d: %.1fs from %.1fs (scenes %s) hook=%r", i, len(windows), w["duration"], w["start"],
                 [timeline["scenes"][s]["id"] for s in w["scenes"]], w["hook"])
        render_short(w, episode, timeline, assets, main_audio_wav, out)
        outputs.append(out)
        outputs.append(write_short_meta(out_dir / f"{base}_Short{i}.txt", w, episode, i))
    return outputs
