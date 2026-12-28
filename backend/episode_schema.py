"""Episode script parsing (bracket text format or JSON) and normalization/validation."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

EXPRESSIONS = {"neutral", "angry", "shocked", "happy", "smirk"}
CAMERA_TAGS = {"static", "zoom_in", "dramatic_zoom", "pan_left", "pan_right", "camera_shake"}
VFX_TAGS = {"speed_lines", "aura_glow", "flash", "fight"}
ACTION_TAGS = CAMERA_TAGS | VFX_TAGS
PARTICLES = {"none", "dust", "embers", "leaves", "sakura", "snow", "rain"}
SHORT_TAGS = {"fight", "dramatic_zoom", "speed_lines", "camera_shake"}
NARRATOR_NAMES = {"narrator", "narration", "voiceover", "vo", "none", ""}
MAX_EPISODE_SECONDS = 60 * 60  # 60 min (single-presenter lessons can run 40-50 min)

DEFAULT_VOICES = [
    "en-US-ChristopherNeural", "en-US-AndrewNeural", "en-US-GuyNeural", "en-US-AriaNeural",
    "en-US-AnaNeural", "en-US-JennyNeural", "en-GB-RyanNeural", "en-GB-SoniaNeural",
]
NARRATOR_VOICE = "en-US-BrianNeural"
# Hindi: only two edge-tts voices exist, so characters without a voice get distinct pitch variations
HINDI_NARRATOR_VOICE = "hi-IN-MadhurNeural"
HINDI_VOICES = [("hi-IN-MadhurNeural", "+0Hz"), ("hi-IN-SwaraNeural", "+0Hz"), ("hi-IN-MadhurNeural", "-12Hz"),
                ("hi-IN-MadhurNeural", "+14Hz"), ("hi-IN-SwaraNeural", "+12Hz"), ("hi-IN-MadhurNeural", "-22Hz")]
DEVANAGARI = re.compile(r"[\u0900-\u097F]")


EXPR_WORDS = [
    ("shocked", ("shock", "surpris", "amaz", "stunn", "scared", "fear", "gasp", "चौंक", "हैरान")),
    ("angry", ("angry", "anger", "furious", "frustrat", "annoy", "rage", "irritat", "गुस्स")),
    ("smirk", ("smirk", "sly", "teas", "sarcas", "mischiev", "wink", "cocky")),
    ("happy", ("happy", "smil", "laugh", "cheer", "excit", "joy", "friendly", "warm", "enthusias", "energetic", "confident",
               "proud", "grin", "खुश", "हँस", "हंस")),
]
MOVE_WORDS = [
    ("enter_left", ("enter", "walks in", "comes in", "arriv")), ("exit_right", ("exit", "leaves", "walks out", "walks away")),
    ("walk_right", ("walk", "moves to", "steps", "paces")), ("jump", ("jump", "leap")), ("dash", ("run", "rush", "dash")),
    ("nod", ("nod", "agree")), ("shake_head", ("shake", "shakes head", "disagree")), ("lean_in", ("point", "lean", "gestur", "explain")),
    ("bounce", ("laugh", "celebrat", "excited", "cheer")), ("recoil", ("recoil", "step back", "flinch", "shock")),
    ("turn", ("turn", "faces")), ("tilt", ("tilt", "think", "wonder", "ponder")), ("power_up", ("power", "aura")),
    ("attack", ("attack", "punch", "strike", "slash", "hits")), ("dodge", ("dodge", "evade")),
]
VOICE_ID = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-[A-Za-z]+Neural$")


def map_expression(expr: str) -> str:
    e = (expr or "").strip().lower()
    if e in EXPRESSIONS:
        return e
    for name, words in EXPR_WORDS:
        if any(w in e for w in words):
            return name
    return "neutral"


def map_move(desc: str) -> str:
    d = (desc or "").strip().lower()
    if d in MOVES:
        return d
    d = d.replace("_", " ")
    for name, words in MOVE_WORDS:
        if any(w in d for w in words):
            return name
    return ""


def split_long_dialogue(text: str, max_words: int = 26) -> List[str]:
    """Lecture paragraphs -> sentence-sized lines, so each subtitle fits on screen."""
    if len(text.split()) <= max_words:
        return [text]
    parts = [p.strip() for p in re.split(r"(?<=[.!?।॥])\s+", text) if p.strip()]
    out: List[str] = []
    for part in parts:
        words = part.split()
        while len(words) > max_words:  # very long sentence: cut at a comma near the middle, else at max_words
            chunk = " ".join(words[:max_words])
            cut = chunk.rfind(",")
            n = len(chunk[:cut].split()) if cut > len(chunk) // 3 else max_words
            out.append(" ".join(words[:n]))
            words = words[n:]
        if words:
            if out and len(out[-1].split()) + len(words) <= max_words // 2:
                out[-1] = out[-1] + " " + " ".join(words)
            else:
                out.append(" ".join(words))
    return out or [text]


def is_hindi_text(text: str) -> bool:
    return bool(DEVANAGARI.search(text or ""))


def speaks_hindi(voice: str) -> bool:
    return str(voice or "").lower().startswith("hi-")

FIELD_ALIASES = {
    "bg": "bg", "background": "bg", "char": "char", "character": "char", "speaker": "char",
    "expr": "expr", "expression": "expr", "emotion": "expr", "action": "action", "actions": "action",
    "camera": "action", "vfx": "action", "voice": "voice", "dialogue": "dialogue", "line": "dialogue",
    "text": "dialogue", "pause": "pause", "particles": "particles", "fx": "particles",
    "short": "short", "short_worthy": "short", "pos": "pos", "position": "pos", "pitch": "pitch",
    "rate": "rate", "aura": "aura", "transition": "transition", "flip": "flip",
    "pose": "pose", "shot": "shot", "cg": "shot", "cutin": "shot", "cut_in": "shot",
    "move": "move", "moves": "move", "motion": "move",
}
from motion import MOVES  # noqa: E402
ACTION_MOVES = {"attack", "dash", "jump", "dodge", "power_up", "hit"}


def _split_fields(body: str) -> List[str]:
    """Split on '|' but not inside quotes."""
    parts, cur, quote = [], [], None
    for ch in body:
        if ch in "\"“”" and (quote is None or ch in "\"”"):
            quote = None if quote else ch
            cur.append(ch)
        elif ch == "|" and quote is None:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] in "\"“'" and v[-1] in "\"”'":
        v = v[1:-1]
    return v.strip()


def _tags(v: str) -> List[str]:
    return [t.strip().lower().replace(" ", "_").replace("-", "_") for t in re.split(r"[,+/;]", v) if t.strip()]


def _truthy(v: Any) -> bool:
    return str(v).strip().lower() in {"1", "true", "yes", "y", "on"}


def parse_script_text(text: str) -> Dict[str, Any]:
    """Parse lines like:
    [Scene 1 | BG: Forest | Char: Hero | Expr: angry | Action: speed_lines | Voice: en-US-ChristopherNeural | Dialogue: "I won't forgive you!"]
    Optional header lines:  Title: ...  /  Series: ...  /  Episode: 3  /  OP: OP_Song.mp3  /  ED: ED_Song.mp3  /  BGM: a.mp3, b.mp3
    """
    episode: Dict[str, Any] = {"scenes": [], "characters": {}}
    scenes: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        m = re.match(r"^\[(.*)\]$", line)
        if not m:
            hm = re.match(r"^(title|series|episode|op|ed|bgm)\s*:\s*(.+)$", line, re.I)
            if hm:
                key, val = hm.group(1).lower(), hm.group(2).strip()
                if key == "episode":
                    episode["episode_number"] = int(re.sub(r"\D", "", val) or 1)
                elif key == "op":
                    episode["op_song"] = val
                elif key == "ed":
                    episode["ed_song"] = val
                elif key == "bgm":
                    episode["bgm"] = [b.strip() for b in val.split(",") if b.strip()]
                else:
                    episode[key] = val
            continue
        fields = _split_fields(m.group(1))
        scene_key = "1"
        entry: Dict[str, str] = {}
        for f in fields:
            sm = re.match(r"^scene\s*[:#]?\s*(\S+)$", f, re.I)
            if sm:
                scene_key = sm.group(1)
                continue
            if ":" not in f:
                continue
            k, v = f.split(":", 1)
            key = FIELD_ALIASES.get(k.strip().lower().replace(" ", "_"))
            if key:
                entry[key] = v.strip()
        if scene_key not in scenes:
            scenes[scene_key] = {"id": scene_key, "lines": [], "actions": []}
            order.append(scene_key)
        sc = scenes[scene_key]
        if "bg" in entry:
            sc["bg"] = _unquote(entry["bg"])
        if "particles" in entry:
            sc["particles"] = entry["particles"].strip().lower()
        if "short" in entry:
            sc["short_worthy"] = _truthy(entry["short"])
        if "transition" in entry:
            sc["transition"] = entry["transition"].strip().lower()
        char = _unquote(entry.get("char", "Narrator"))
        ln: Dict[str, Any] = {
            "char": char,
            "expr": entry.get("expr", "").strip().lower() or None,
            "dialogue": _unquote(entry.get("dialogue", "")),
            "actions": _tags(entry.get("action", "")),
        }
        for k in ("voice", "pitch", "rate"):
            if entry.get(k):
                ln[k] = entry[k].strip()
        if entry.get("pose"):
            ln["pose"] = _unquote(entry["pose"])
        if entry.get("shot"):
            ln["shot"] = _unquote(entry["shot"])
        if entry.get("move"):
            ln["moves"] = _tags(entry["move"])
        if entry.get("pause"):
            try:
                ln["pause"] = float(re.sub(r"[^0-9.]", "", entry["pause"]))
            except ValueError:
                pass
        sc["lines"].append(ln)
        if char.lower() not in NARRATOR_NAMES:
            ch = episode["characters"].setdefault(char, {})
            for k in ("voice", "pitch", "rate"):
                if entry.get(k) and k not in ch:
                    ch[k] = entry[k].strip()
            if entry.get("pos"):
                ch["position"] = entry["pos"].strip().lower()
            if entry.get("aura"):
                ch["aura_color"] = entry["aura"].strip()
            if entry.get("flip"):
                ch["flip"] = _truthy(entry["flip"])
    episode["scenes"] = [scenes[k] for k in order]
    return episode


def load_episode_file(path: str | Path) -> Dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8-sig")
    stripped = text.lstrip()
    if stripped.startswith("{"):
        data = json.loads(text)
        if isinstance(data.get("script_text"), str) and not data.get("scenes"):
            parsed = parse_script_text(data["script_text"])
            parsed_chars = parsed.pop("characters", {})
            for k, v in parsed.items():
                data.setdefault(k, v)
            data["scenes"] = parsed["scenes"]
            chars = data.setdefault("characters", {})
            for name, cfg in parsed_chars.items():
                merged = dict(cfg)
                merged.update(chars.get(name, {}))
                chars[name] = merged
        return data
    return parse_script_text(text)


def is_narrator(name: str) -> bool:
    return (name or "").strip().lower() in NARRATOR_NAMES


def normalize_episode(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Return (normalized episode, warnings). Raises ValueError on fatal problems."""
    warnings: List[str] = []
    scenes_in = raw.get("scenes") or []
    if not scenes_in:
        raise ValueError("Episode has no scenes.")
    chars_in: Dict[str, Dict[str, Any]] = dict(raw.get("characters") or {})
    ep: Dict[str, Any] = {
        "title": str(raw.get("title") or "Untitled Episode"),
        "series": str(raw.get("series") or "My Anime Series"),
        "episode_number": int(raw.get("episode_number") or 1),
        "op_song": raw.get("op_song") or None,
        "ed_song": raw.get("ed_song") or None,
        "bgm": [b for b in (raw.get("bgm") or []) if b],
        "bgm_volume_db": float(raw.get("bgm_volume_db", -22)),
        "theme_max_seconds": float(raw.get("theme_max_seconds", 90)),
        "settings": {
            "letterbox": bool((raw.get("settings") or {}).get("letterbox", True)),
            "subtitles": bool((raw.get("settings") or {}).get("subtitles", True)),
            "shorts_count": (raw.get("settings") or {}).get("shorts_count", "auto"),
            "default_particles": str((raw.get("settings") or {}).get("default_particles", "dust")).lower(),
        },
        "characters": {},
        "scenes": [],
    }
    voice_cycle = 0
    for i, sc in enumerate(scenes_in):
        lines_out = []
        scene_actions = set(_tags(",".join(sc.get("actions", []))) if isinstance(sc.get("actions"), list)
                            else _tags(str(sc.get("actions", ""))))
        for key in ("camera", "vfx"):
            v = sc.get(key)
            if isinstance(v, list):
                scene_actions |= set(_tags(",".join(v)))
            elif v:
                scene_actions |= set(_tags(str(v)))
        for j, ln in enumerate(sc.get("lines") or []):
            char = str(ln.get("char") or ln.get("character") or "Narrator").strip()
            expr = (ln.get("expr") or ln.get("expression") or "").strip().lower() or None
            if expr and expr not in EXPRESSIONS:
                expr = map_expression(expr)  # "friendly and confident" -> happy
            acts = ln.get("actions") or ln.get("action") or []
            acts = _tags(",".join(acts)) if isinstance(acts, list) else _tags(str(acts))
            bad = [a for a in acts if a not in ACTION_TAGS]
            if bad:
                warnings.append(f"Scene {sc.get('id', i + 1)} line {j + 1}: unknown action(s) {bad} ignored")
            acts = [a for a in acts if a in ACTION_TAGS]
            dialogue = str(ln.get("dialogue") or "").strip()
            pause = float(ln.get("pause", 0.45 if dialogue else 1.5))
            out = {"char": char, "expr": expr, "dialogue": dialogue, "actions": acts, "pause": max(0.0, min(pause, 10.0))}
            for k in ("voice", "pitch", "rate"):
                if ln.get(k):
                    out[k] = str(ln[k]).strip()
            if out.get("voice") and not VOICE_ID.match(out["voice"]):
                out.pop("voice")  # a description like "Clear, energetic teaching voice" -> use the cast voice
            if ln.get("pose"):
                out["pose"] = str(ln["pose"]).strip().lower().replace(" ", "_")
            if ln.get("shot"):
                out["shot"] = str(ln["shot"]).strip()
            mv = ln.get("moves") or ln.get("move") or []
            mv = _tags(",".join(mv)) if isinstance(mv, list) else _tags(str(mv))
            out["moves"] = [x for x in dict.fromkeys(map_move(m) for m in mv) if x]  # free-text actions -> moves
            chunks = split_long_dialogue(dialogue) if dialogue else [dialogue]
            for ci, chunk in enumerate(chunks):
                part = dict(out, dialogue=chunk)
                if ci:
                    part["moves"] = []
                    part.pop("pose", None)
                    part.pop("shot", None)
                if ci < len(chunks) - 1:
                    part["pause"] = 0.25
                lines_out.append(part)
            if not is_narrator(char) and char not in chars_in:
                chars_in[char] = {}
            if not is_narrator(char) and out.get("voice") and not chars_in[char].get("voice"):
                chars_in[char]["voice"] = out["voice"]
        if not lines_out:
            warnings.append(f"Scene {sc.get('id', i + 1)} has no lines; skipped")
            continue
        particles = str(sc.get("particles") or ep["settings"]["default_particles"]).lower()
        if particles not in PARTICLES:
            warnings.append(f"Scene {sc.get('id', i + 1)}: unknown particles '{particles}', using dust")
            particles = "dust"
        all_acts = scene_actions | {a for l in lines_out for a in l["actions"]}
        ep["scenes"].append({
            "id": len(ep["scenes"]) + 1,
            "label": str(sc.get("id", i + 1)),
            "bg": str(sc.get("bg") or (ep["scenes"][-1]["bg"] if ep["scenes"] else "default")),  # no BG: keep the last one
            "particles": particles,
            "actions": sorted(a for a in scene_actions if a in ACTION_TAGS),
            "short_worthy": bool(sc.get("short_worthy", False)) or bool(all_acts & SHORT_TAGS),
            "short_score": len(all_acts & SHORT_TAGS) + (3 if sc.get("short_worthy") else 0)
                           + (1 if any(l.get("shot") for l in lines_out) else 0)
                           + (1 if any(set(l["moves"]) & ACTION_MOVES for l in lines_out) else 0),
            "transition": str(sc.get("transition") or "cut").lower(),
            "lines": lines_out,
        })
    if not ep["scenes"]:
        raise ValueError("No usable scenes after validation.")
    # who speaks Hindi (Devanagari) text? an English voice returns no audio for it
    hindi_speakers = {("__narrator__" if is_narrator(l["char"]) else l["char"])
                      for sc in ep["scenes"] for l in sc["lines"] if is_hindi_text(l["dialogue"])}
    for sc in ep["scenes"]:
        for l in sc["lines"]:
            if l.get("voice") and is_hindi_text(l["dialogue"]) and not speaks_hindi(l["voice"]):
                warnings.append(f"'{l['char']}': {l['voice']} cannot speak Hindi; using the character's Hindi voice")
                del l["voice"]
    hindi_cycle = 0
    for name, cfg in chars_in.items():
        cfg = dict(cfg or {})
        if cfg.get("voice") and not VOICE_ID.match(str(cfg["voice"]).strip()):
            cfg.pop("voice")
        if name in hindi_speakers and not speaks_hindi(cfg.get("voice", "")):
            if cfg.get("voice"):
                warnings.append(f"Character '{name}' speaks Hindi but {cfg['voice']} is not a Hindi voice; switched")
            cfg["voice"], auto_pitch = HINDI_VOICES[hindi_cycle % len(HINDI_VOICES)]
            if not cfg.get("pitch") or str(cfg.get("pitch")).strip() in ("+0Hz", "0Hz", "0"):
                cfg["pitch"] = auto_pitch
            hindi_cycle += 1
        if not cfg.get("voice"):
            cfg["voice"] = DEFAULT_VOICES[voice_cycle % len(DEFAULT_VOICES)]
            voice_cycle += 1
            warnings.append(f"Character '{name}' has no voice; assigned {cfg['voice']}")
        ep["characters"][name] = {
            "voice": cfg["voice"],
            "pitch": str(cfg.get("pitch") or "+0Hz"),
            "rate": str(cfg.get("rate") or "+0%"),
            "volume": str(cfg.get("volume") or "+0%"),
            "image": cfg.get("image") or name,
            "position": str(cfg.get("position") or "auto").lower(),
            "flip": bool(cfg.get("flip", False)),
            "aura_color": cfg.get("aura_color") or "#ffb347",
            "face": cfg.get("face"),
        }
    # two characters with the same voice and pitch sound identical: nudge the later ones apart
    def _hz(v: str) -> int:
        m = re.match(r"\s*([+-]?\d+)", str(v or "0"))
        return int(m.group(1)) if m else 0
    used = set()
    for name, c in ep["characters"].items():
        base = _hz(c["pitch"])
        for off in (0, -12, 14, -22, 24, -30, 32):
            if all(abs(base + off - u) >= 8 for vv, u in used if vv == c["voice"]):
                if off:
                    warnings.append(f"Character '{name}' had the same voice as another; pitch set to {base + off:+d}Hz")
                c["pitch"] = f"{base + off:+d}Hz"
                used.add((c["voice"], base + off))
                break
    narrator = raw.get("narrator") or {}
    nar_voice = narrator.get("voice") or NARRATOR_VOICE
    if "__narrator__" in hindi_speakers and not speaks_hindi(nar_voice):
        nar_voice = HINDI_NARRATOR_VOICE
    ep["narrator"] = {"voice": nar_voice, "pitch": narrator.get("pitch", "+0Hz"),
                      "rate": narrator.get("rate", "+0%"), "volume": "+0%"}
    est = estimate_duration(ep)
    if est > MAX_EPISODE_SECONDS:
        raise ValueError(f"Estimated runtime {est / 60:.1f} min exceeds the {MAX_EPISODE_SECONDS // 60} minute cap.")
    return ep, warnings


def estimate_line_seconds(text: str, rate: str = "+0%") -> float:
    if not text:
        return 0.0
    try:
        r = 1 + float(re.sub(r"[^0-9.\-]", "", rate) or 0) / 100.0
    except ValueError:
        r = 1.0
    cjk = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", text))
    words = len(re.findall(r"[A-Za-z0-9\u0900-\u097F']+", text))
    return (words / 2.6 + cjk / 7.0) / max(r, 0.3) + 0.3


def estimate_duration(ep: Dict[str, Any]) -> float:
    total = 0.0
    for sc in ep["scenes"]:
        total += 1.2
        for ln in sc["lines"]:
            cfg = ep["characters"].get(ln["char"], {})
            total += estimate_line_seconds(ln["dialogue"], ln.get("rate") or cfg.get("rate", "+0%")) + ln["pause"]
    return total
