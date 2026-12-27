"""1080p 24fps 2D anime scene renderer with parallax layers, camera/VFX presets, subtitles and
memory-safe chunked FFmpeg encoding (one .mp4 per scene, concatenated losslessly afterwards).
"""
from __future__ import annotations

import gc
import logging
import math
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from common import (FPS, HEIGHT, WIDTH, additive_blend, alpha_blend, close_video_pipe, ease_in_out, ease_out,
                    hex_to_bgr, open_video_pipe, pil_to_bgra, render_text_rgba)
from episode_schema import is_narrator
from face_animator import CharacterAnimator, make_placeholder_character
from motion import build_tracks

log = logging.getLogger("anime.video")

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".mp4", ".mov", ".webm", ".mkv"}


@dataclass
class RenderConfig:
    width: int = WIDTH
    height: int = HEIGHT
    letterbox: bool = True
    letterbox_px: int = 68
    subtitles: bool = True
    crf: int = 21
    threads: int = 0


# ======================================================================================
# Assets
# ======================================================================================
class AssetLibrary:
    """Index of downloaded assets by lower-cased file stem (Hero.png -> 'hero')."""

    def __init__(self, root: str | Path, work_dir: str | Path):
        self.root = Path(root)
        self.work = Path(work_dir)
        self.work.mkdir(parents=True, exist_ok=True)
        self.images: Dict[str, Path] = {}
        self.audio: Dict[str, Path] = {}
        self.kind_files: Dict[str, List[Path]] = {"characters": [], "backgrounds": []}
        if self.root.exists():
            for p in sorted(self.root.rglob("*")):
                if not p.is_file():
                    continue
                ext = p.suffix.lower()
                if ext in IMAGE_EXT:
                    kind = p.parent.name.lower()
                    if kind in ("characters", "backgrounds"):
                        self.kind_files[kind].append(p)
                    self.images.setdefault(p.stem.lower(), p)
                    self.images.setdefault(p.name.lower(), p)
                elif ext in AUDIO_EXT:
                    self.audio.setdefault(p.stem.lower(), p)
                    self.audio.setdefault(p.name.lower(), p)

    @staticmethod
    def _key(name: str) -> str:
        return (name or "").strip().lower()

    def find_image(self, name: str) -> Optional[Path]:
        k = self._key(name)
        return self.images.get(k) or self.images.get(Path(k).stem)

    def find_audio(self, name: Optional[str]) -> Optional[Path]:
        if not name:
            return None
        k = self._key(name)
        return self.audio.get(k) or self.audio.get(Path(k).stem)

    def character(self, name: str, image_hint: Optional[str]) -> Path:
        p = self.find_image(image_hint or name) or self.find_image(name)
        if p:
            return p
        out = self.work / f"placeholder_{name}.png"
        if not out.exists():
            log.warning("Character image for '%s' not found; using procedural placeholder", name)
            make_placeholder_character(name, out)
        return out

    def pose_image(self, name: str, image_hint: Optional[str], pose: str) -> Optional[Path]:
        """Hero + 'fight' -> Hero_fight.png / Hero-fight.png / 'Hero fight.png'."""
        bases = [name] + ([Path(image_hint).stem] if image_hint else [])
        for b in bases:
            for sep in ("_", "-", " "):
                p = self.find_image(f"{b}{sep}{pose}")
                if p:
                    return p
        return None

    def background(self, name: str) -> Path:
        p = self.find_image(name)
        if p:
            return p
        out = self.work / f"procedural_bg_{''.join(c for c in name if c.isalnum()) or 'default'}.png"
        if not out.exists():
            log.warning("Background '%s' not found; generating procedural background", name)
            cv2.imwrite(str(out), procedural_background(name))
        return out


def procedural_background(name: str, w: int = WIDTH, h: int = HEIGHT) -> np.ndarray:
    n = name.lower()
    palettes = {
        "night": ((60, 20, 10), (120, 60, 40), (30, 40, 30)),
        "forest": ((230, 200, 150), (180, 220, 200), (40, 110, 50)),
        "city": ((230, 180, 140), (200, 200, 220), (90, 90, 100)),
        "school": ((240, 210, 160), (220, 235, 245), (120, 150, 170)),
        "sunset": ((120, 90, 200), (90, 160, 255), (60, 60, 110)),
        "fire": ((40, 40, 120), (30, 100, 230), (20, 30, 60)),
        "battle": ((70, 70, 90), (120, 140, 180), (50, 60, 70)),
    }
    top, mid, ground = next((v for k, v in palettes.items() if k in n), ((235, 190, 130), (240, 225, 200), (90, 140, 90)))
    img = np.zeros((h, w, 3), np.float32)
    for y in range(h):
        k = y / h
        c = np.array(top) * (1 - k) + np.array(mid) * k if k < 0.65 else np.array(mid)
        img[y] = c
    rng = np.random.default_rng(sum(ord(c) for c in n))
    for layer in range(3):
        base_y = h * (0.55 + 0.1 * layer)
        amp = h * (0.08 - 0.02 * layer)
        freq = rng.uniform(1.5, 3.5)
        ph = rng.uniform(0, 6.28)
        xs = np.arange(w)
        ys = base_y + amp * np.sin(xs / w * freq * 6.28 + ph) + amp * 0.4 * np.sin(xs / w * freq * 15 + ph * 2)
        shade = np.array(ground) * (0.6 + 0.2 * layer)
        pts = np.vstack([np.stack([xs, ys], 1), [[w, h], [0, h]]]).astype(np.int32)
        cv2.fillPoly(img, [pts], shade.tolist())
    img = cv2.GaussianBlur(img, (0, 0), 2.5)
    return np.clip(img, 0, 255).astype(np.uint8)


def cover_resize(img: np.ndarray, w: int, h: int) -> np.ndarray:
    ih, iw = img.shape[:2]
    s = max(w / iw, h / ih)
    r = cv2.resize(img, (int(math.ceil(iw * s)), int(math.ceil(ih * s))),
                   interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    y0, x0 = (r.shape[0] - h) // 2, (r.shape[1] - w) // 2
    return r[y0:y0 + h, x0:x0 + w].copy()


def load_background(path: Path, w: int, h: int, overscan: float = 1.22) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        img = procedural_background(path.stem, w, h)
    return cover_resize(img, int(w * overscan), int(h * overscan))


_ANIMATORS: Dict[Tuple[str, str, int, bool], CharacterAnimator] = {}


def get_animator(name: str, path: Path, height: int, cfg: Dict[str, Any]) -> CharacterAnimator:
    key = (name, str(path), height, bool(cfg.get("flip")))
    if key not in _ANIMATORS:
        if len(_ANIMATORS) >= 16:  # bounds RAM per worker (each animator caches its sprites)
            _ANIMATORS.clear()
        _ANIMATORS[key] = CharacterAnimator(name, str(path), height, cfg.get("face"),
                                            hex_to_bgr(cfg.get("aura_color", "#ffb347")), bool(cfg.get("flip")))
    return _ANIMATORS[key]


# ======================================================================================
# Particles
# ======================================================================================
class ParticleField:
    def __init__(self, kind: str, seed: int, w: int, h: int):
        self.kind, self.w, self.h = kind, w, h
        counts = {"dust": 70, "embers": 60, "leaves": 26, "sakura": 40, "snow": 120, "rain": 220, "none": 0}
        n = counts.get(kind, 0)
        rng = np.random.default_rng(seed)
        self.n = n
        self.x0 = rng.uniform(0, w + 200, n)
        self.y0 = rng.uniform(0, h + 200, n)
        self.size = rng.uniform(1, 1, n)
        self.phase = rng.uniform(0, 6.28, n)
        if kind == "dust":
            self.vx, self.vy, self.size = rng.uniform(-12, 12, n), rng.uniform(-10, 4, n), rng.uniform(1.2, 3.2, n)
        elif kind == "embers":
            self.vx, self.vy, self.size = rng.uniform(-25, 25, n), rng.uniform(-90, -40, n), rng.uniform(2, 5, n)
        elif kind in ("leaves", "sakura"):
            self.vx, self.vy = rng.uniform(40, 110, n), rng.uniform(35, 80, n)
            self.size = rng.uniform(7, 14, n) if kind == "leaves" else rng.uniform(5, 9, n)
        elif kind == "snow":
            self.vx, self.vy, self.size = rng.uniform(-15, 15, n), rng.uniform(40, 90, n), rng.uniform(2, 5, n)
        elif kind == "rain":
            self.vx, self.vy, self.size = rng.uniform(-160, -120, n), rng.uniform(1300, 1700, n), rng.uniform(14, 30, n)
        else:
            self.vx = self.vy = np.zeros(n)

    def draw(self, frame: np.ndarray, t: float, shift: Tuple[float, float], zoom: float) -> None:
        if self.n == 0:
            return
        W, H = self.w + 200, self.h + 200
        sway = 18 * np.sin(t * 1.3 + self.phase) if self.kind in ("leaves", "sakura", "snow", "dust") else 0
        xs = np.mod(self.x0 + self.vx * t + sway + shift[0], W) - 100
        ys = np.mod(self.y0 + self.vy * t + shift[1], H) - 100
        cx, cy = self.w / 2, self.h / 2
        xs = (xs - cx) * zoom + cx
        ys = (ys - cy) * zoom + cy
        sz = self.size * zoom
        for i in range(self.n):
            x, y, s = int(xs[i]), int(ys[i]), float(sz[i])
            if x < -20 or y < -20 or x > self.w + 20 or y > self.h + 20:
                continue
            if self.kind == "dust":
                cv2.circle(frame, (x, y), max(1, int(s)), (225, 235, 245), -1, cv2.LINE_AA)
            elif self.kind == "embers":
                flick = 0.6 + 0.4 * math.sin(t * 9 + self.phase[i])
                cv2.circle(frame, (x, y), int(s * 1.8), (20, int(70 * flick), int(160 * flick)), -1, cv2.LINE_AA)
                cv2.circle(frame, (x, y), max(1, int(s * 0.7)), (120, 210, 255), -1, cv2.LINE_AA)
            elif self.kind in ("leaves", "sakura"):
                ang = math.degrees(self.phase[i] + t * 2.2) % 360
                col = (60, 150, 90) if self.kind == "leaves" else (200, 180, 255)
                if self.kind == "leaves" and i % 3 == 0:
                    col = (40, 120, 200)
                cv2.ellipse(frame, (x, y), (int(s), max(1, int(s * 0.45))), ang, 0, 360, col, -1, cv2.LINE_AA)
            elif self.kind == "snow":
                cv2.circle(frame, (x, y), max(1, int(s)), (250, 250, 255), -1, cv2.LINE_AA)
            elif self.kind == "rain":
                cv2.line(frame, (x, y), (int(x - s * 0.12), int(y + s)), (210, 200, 190), 1, cv2.LINE_AA)


def transform_sprite(img: np.ndarray, sx: float, sy: float, rot_deg: float = 0.0, flip: bool = False,
                     pivot: Optional[Tuple[float, float]] = None) -> Tuple[np.ndarray, Tuple[float, float]]:
    """Scale / rotate / flip a sprite around a pivot (default: bottom-centre = the feet).

    Returns (transformed image, pivot position inside it) so callers can place the pivot on screen.
    Works for BGRA uint8 sprites and single-channel float masks.
    """
    h, w = img.shape[:2]
    px, py = pivot if pivot is not None else (w / 2.0, float(h))
    if flip:
        img = img[:, ::-1]
        px = w - px
    sx, sy = max(sx, 0.01), max(sy, 0.01)
    if abs(rot_deg) < 0.05:
        nw, nh = max(1, int(round(w * sx))), max(1, int(round(h * sy)))
        return cv2.resize(np.ascontiguousarray(img), (nw, nh), interpolation=cv2.INTER_LINEAR), (px * nw / w, py * nh / h)
    th = math.radians(rot_deg)
    c, s = math.cos(th), math.sin(th)
    # screen-space: x' = c*sx*(x-px) - s*sy*(y-py),  y' = s*sx*(x-px) + c*sy*(y-py)  (clockwise for +deg)
    A = np.array([[c * sx, -s * sy], [s * sx, c * sy]], np.float64)
    corners = np.array([[0 - px, 0 - py], [w - px, 0 - py], [0 - px, h - py], [w - px, h - py]], np.float64) @ A.T
    mn, mx = corners.min(axis=0), corners.max(axis=0)
    out_w, out_h = int(math.ceil(mx[0] - mn[0])) + 2, int(math.ceil(mx[1] - mn[1])) + 2
    M = np.zeros((2, 3), np.float64)
    M[:, :2] = A
    M[:, 2] = -A @ np.array([px, py]) - mn + 1
    border = (0, 0, 0, 0) if img.ndim == 3 else 0
    out = cv2.warpAffine(np.ascontiguousarray(img), M, (out_w, out_h), flags=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=border)
    return out, (float(-mn[0] + 1), float(-mn[1] + 1))


def draw_impact_burst(frame: np.ndarray, center: Tuple[float, float], progress: float, seed: int) -> None:
    """Spiky white/yellow star burst where an attack lands (anime hit effect)."""
    cx, cy = center
    rng = np.random.default_rng(seed + 31)
    k = ease_out(progress)
    r_out = 60 + 240 * k
    r_in = r_out * 0.42
    n = 14
    pts = []
    for i in range(n * 2):
        ang = i * math.pi / n + rng.uniform(-0.08, 0.08)
        r = (r_out * rng.uniform(0.8, 1.15)) if i % 2 == 0 else r_in
        pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
    poly = np.array(pts, np.int32)
    overlay = frame.copy()
    cv2.fillPoly(overlay, [poly], (90, 230, 255), cv2.LINE_AA)
    inner = ((poly - np.array([cx, cy])) * 0.6 + np.array([cx, cy])).astype(np.int32)
    cv2.fillPoly(overlay, [inner], (255, 255, 255), cv2.LINE_AA)
    cv2.polylines(overlay, [poly], True, (20, 20, 20), 4, cv2.LINE_AA)
    alpha = 1.0 - progress * 0.7
    frame[:] = cv2.addWeighted(overlay, alpha, frame, 1 - alpha, 0)


def draw_speed_lines(frame: np.ndarray, frame_idx: int, center: Tuple[float, float], seed: int) -> None:
    H, W = frame.shape[:2]
    rng = np.random.default_rng(seed * 1009 + frame_idx // 2)
    cx, cy = center
    R = math.hypot(W, H)
    polys_black, polys_white = [], []
    for _ in range(80):
        th = rng.uniform(0, 2 * math.pi)
        rx, ry = W * rng.uniform(0.28, 0.44), H * rng.uniform(0.30, 0.46)
        inner = (cx + math.cos(th) * rx, cy + math.sin(th) * ry)
        d = rng.uniform(0.003, 0.011)
        o1 = (cx + math.cos(th - d) * R, cy + math.sin(th - d) * R)
        o2 = (cx + math.cos(th + d) * R, cy + math.sin(th + d) * R)
        poly = np.array([inner, o1, o2], np.int32)
        (polys_white if rng.random() < 0.3 else polys_black).append(poly)
    cv2.fillPoly(frame, polys_black, (10, 10, 10), cv2.LINE_AA)
    cv2.fillPoly(frame, polys_white, (250, 250, 250), cv2.LINE_AA)


# ======================================================================================
# Text cards
# ======================================================================================
def subtitle_sprite(name: str, dialogue: str, narrator: bool) -> np.ndarray:
    body = render_text_rgba(dialogue, 54, fill=(255, 255, 255, 255), stroke_width=6, max_width=1500, shadow=3)
    if narrator or not name:
        return pil_to_bgra(body)
    label = render_text_rgba(name.upper(), 38, fill=(255, 221, 51, 255), stroke_width=5)
    w = max(body.width, label.width)
    gap = 8
    canvas = Image.new("RGBA", (w, label.height + gap + body.height), (0, 0, 0, 0))
    canvas.alpha_composite(label, ((w - label.width) // 2, 0))
    canvas.alpha_composite(body, ((w - body.width) // 2, label.height + gap))
    return pil_to_bgra(canvas)


def make_title_card(episode: Dict[str, Any], out_png: Optional[str | Path] = None) -> np.ndarray:
    W, H = WIDTH, HEIGHT
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    band = np.zeros((H, W, 4), np.uint8)
    y0, y1 = int(H * 0.30), int(H * 0.72)
    grad = np.abs(np.linspace(-1, 1, y1 - y0))[:, None]
    band[y0:y1, :, 3] = ((1 - grad ** 3) * 170).astype(np.uint8)
    card.alpha_composite(Image.fromarray(band, "RGBA"))
    series = render_text_rgba(episode["series"].upper(), 112, fill=(255, 255, 255, 255), stroke_width=9, max_width=1700, shadow=5)
    ep = render_text_rgba(f"EPISODE {episode['episode_number']}", 52, fill=(255, 221, 51, 255), stroke_width=6)
    title = render_text_rgba(episode["title"], 70, fill=(255, 255, 255, 255), stroke_width=7, max_width=1600)
    total = series.height + ep.height + title.height + 30
    y = (H - total) // 2
    for img in (series, ep, title):
        card.alpha_composite(img, ((W - img.width) // 2, y))
        y += img.height + 15
    if out_png:
        card.save(str(out_png))
    return pil_to_bgra(card)


def make_credits(episode: Dict[str, Any]) -> np.ndarray:
    lines: List[Tuple[str, int, Tuple[int, int, int, int]]] = [
        (episode["series"].upper(), 64, (255, 221, 51, 255)), (f"Episode {episode['episode_number']}: {episode['title']}", 40, (255, 255, 255, 255)),
        ("", 40, (0, 0, 0, 0)), ("CAST", 52, (255, 221, 51, 255)),
    ]
    for name, cfg in episode["characters"].items():
        lines.append((f"{name}  -  {cfg['voice'].split('-')[-1].replace('Neural', '')} (Neural TTS)", 38, (255, 255, 255, 255)))
    lines += [("", 40, (0, 0, 0, 0)), ("MUSIC", 52, (255, 221, 51, 255)),
              ("Royalty-free / procedurally generated score", 36, (255, 255, 255, 255)),
              ("", 40, (0, 0, 0, 0)), ("ANIMATION", 52, (255, 221, 51, 255)),
              ("Auto Anime Studio pipeline", 36, (255, 255, 255, 255)),
              ("", 60, (0, 0, 0, 0)), ("Thanks for watching!", 56, (255, 255, 255, 255)),
              (f"Subscribe for Episode {episode['episode_number'] + 1}", 44, (255, 221, 51, 255))]
    rendered = [render_text_rgba(t, s, fill=c, stroke_width=5, max_width=860) if t else Image.new("RGBA", (10, s), (0, 0, 0, 0))
                for t, s, c in lines]
    w = 900
    h = sum(r.height + 18 for r in rendered)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    y = 0
    for r in rendered:
        canvas.alpha_composite(r, ((w - r.width) // 2, y))
        y += r.height + 18
    return pil_to_bgra(canvas)


# ======================================================================================
# Scene renderer
# ======================================================================================
class SceneRenderer:
    def __init__(self, episode: Dict[str, Any], scene: Dict[str, Any], assets: AssetLibrary, config: RenderConfig,
                 fade_in: bool = False, fade_out: bool = False):
        self.ep, self.sc, self.cfg = episode, scene, config
        self.W, self.H = config.width, config.height
        self.fade_in = fade_in or scene.get("transition") == "fade"
        self.fade_out = fade_out or scene.get("transition") == "fade"
        self.seed = int(scene["id"]) * 7919 + episode.get("episode_number", 1)
        self.bg = load_background(assets.background(scene["bg"]), self.W, self.H)
        self.particles = ParticleField(scene.get("particles", "dust"), self.seed, self.W, self.H)
        self.cast: List[str] = []
        for ln in scene["lines"]:
            if not is_narrator(ln["char"]) and ln["char"] not in self.cast and len(self.cast) < 3:
                self.cast.append(ln["char"])
        n = len(self.cast)
        char_h = int(self.H * (0.84 if n <= 2 else 0.74))
        auto = {1: [0.5], 2: [0.27, 0.73], 3: [0.18, 0.5, 0.82]}.get(n, [])
        posmap = {"left": 0.25, "center": 0.5, "right": 0.75, "far_left": 0.15, "far_right": 0.85}
        self.assets, self.char_h = assets, char_h
        self.actors: Dict[str, Dict[str, Any]] = {}
        for i, name in enumerate(self.cast):
            ccfg = episode["characters"].get(name, {})
            anim = get_animator(name, assets.character(name, ccfg.get("image")), char_h, ccfg)
            pos = ccfg.get("position", "auto")
            x = posmap[pos] if pos in posmap else auto[i]
            self.actors[name] = {"anims": {"default": anim}, "cfg": ccfg, "x": x * self.W, "base_y": self.H + char_h * 0.14,
                                 "glow_color": np.array(hex_to_bgr(ccfg.get("aura_color", "#ffb347")), np.float32)}
        # starting pose = pose of the character's first line in this scene; preload every pose used
        self.start_pose: Dict[str, str] = {}
        for ln in scene["lines"]:
            if ln["char"] in self.actors:
                self.start_pose.setdefault(ln["char"], ln.get("pose") or "default")
                if ln.get("pose"):
                    self._anim(ln["char"], ln["pose"])
        # full-screen action shots (AI illustrations), shown during their line
        self.shots: Dict[str, np.ndarray] = {}
        for ln in scene["lines"]:
            shot = ln.get("shot")
            if shot and shot not in self.shots:
                p = assets.find_image(shot)
                if p is None:
                    log.warning("Action shot '%s' not found in assets; showing the normal scene instead", shot)
                    continue
                img = cv2.imread(str(p), cv2.IMREAD_COLOR)
                if img is not None:
                    self.shots[shot] = cover_resize(img, int(self.W * 1.12), int(self.H * 1.12))
        # procedural acting: idle sway, auto gestures from expressions, scripted moves, attack impacts
        self.tracks = build_tracks(
            scene["lines"],
            {n: {"x": a["x"], "sprite_w": a["anims"]["default"].base.shape[1], "phase": a["anims"]["default"].phase}
             for n, a in self.actors.items()},
            self.W, self._window)
        self.impacts = sorted((it, tgt) for tr in self.tracks.values() for it, tgt in tr.impacts)
        self.subs: List[Optional[np.ndarray]] = []
        for ln in scene["lines"]:
            if config.subtitles and ln.get("dialogue"):
                self.subs.append(subtitle_sprite(ln["char"], ln["dialogue"], is_narrator(ln["char"])))
            else:
                self.subs.append(None)
        self.speaker_screen_x: Optional[float] = None

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _window(ln: Dict[str, Any]) -> Tuple[float, float]:
        end = ln["end"] + min(ln.get("pause", 0.4), 0.4) if ln.get("dialogue") else ln["start"] + max(ln.get("pause", 1.0), 0.6)
        return ln["start"], end

    def _anim(self, name: str, pose: Optional[str]) -> CharacterAnimator:
        """Animator for a character pose (Hero + 'fight' -> Hero_fight.png); falls back to the base image."""
        a = self.actors[name]
        pose = (pose or "default").lower()
        if pose not in a["anims"]:
            p = self.assets.pose_image(name, a["cfg"].get("image"), pose)
            if p is None:
                log.warning("Pose image '%s_%s' not found; using the base image of %s", name, pose, name)
                a["anims"][pose] = a["anims"]["default"]
            else:
                anim = get_animator(f"{name}_{pose}", p, self.char_h, a["cfg"])
                anim.phase = a["anims"]["default"].phase  # keep blink rhythm across poses
                a["anims"][pose] = anim
        return a["anims"][pose]

    def _world_eye(self, name: str, pose: Optional[str] = None) -> Tuple[float, float]:
        a = self.actors[name]
        anim = self._anim(name, pose)
        h, w = anim.base.shape[:2]
        ex, ey = anim.eye_anchor
        return a["x"] - w / 2 + ex, a["base_y"] - h + ey

    # ------------------------------------------------------------------ frames
    def frames(self) -> Iterator[np.ndarray]:
        sc, W, H = self.sc, self.W, self.H
        lines = sc["lines"]
        n_frames = int(sc["frames"])
        exprs = {name: "neutral" for name in self.cast}
        poses = {name: self.start_pose.get(name, "default") for name in self.cast}
        prev_pose: Dict[str, str] = {}
        pose_changed: Dict[str, float] = {}
        expr_ptr = 0
        zoom, focus = 1.0, np.array([W / 2, H * 0.45], np.float64)
        pan_x = 0.0
        center = np.array([W / 2, H / 2], np.float64)
        rng = np.random.default_rng(self.seed)
        scene_acts = set(sc.get("actions", []))
        lb = self.cfg.letterbox_px if self.cfg.letterbox else 0
        for f in range(n_frames):
            t = f / FPS
            while expr_ptr < len(lines) and lines[expr_ptr]["start"] <= t:
                ln = lines[expr_ptr]
                if ln.get("expr") and ln["char"] in exprs:
                    exprs[ln["char"]] = ln["expr"]
                if ln.get("pose") and ln["char"] in poses and ln["pose"] != poses[ln["char"]]:
                    prev_pose[ln["char"]] = poses[ln["char"]]
                    pose_changed[ln["char"]] = ln["start"]
                    poses[ln["char"]] = ln["pose"]
                expr_ptr += 1
            active_shot = None
            for ln in lines:
                if ln.get("shot") in self.shots:
                    s_, e_ = self._window(ln)
                    if s_ <= t < e_:
                        active_shot = (ln["shot"], s_, e_)
            speaking_idx = next((i for i, ln in enumerate(lines) if ln.get("dialogue") and ln["start"] <= t < ln["end"]), None)
            acts = set(scene_acts)
            act_windows: List[Tuple[str, float, float]] = []
            for ln in lines:
                s, e = self._window(ln)
                if s <= t < e:
                    for a in ln["actions"]:
                        acts.add(a)
                        act_windows.append((a, s, e))
            focus_char = None
            if speaking_idx is not None and lines[speaking_idx]["char"] in self.actors:
                focus_char = lines[speaking_idx]["char"]
            else:
                recent = [ln["char"] for ln in lines if ln["start"] <= t and ln["char"] in self.actors]
                focus_char = recent[-1] if recent else (self.cast[0] if self.cast else None)
            speaker = lines[speaking_idx]["char"] if speaking_idx is not None else None
            states = {n: self.tracks[n].state(t, speaking=(n == speaker)) for n in self.cast}
            recent_impact = next(((it, tgt) for it, tgt in self.impacts if 0 <= t - it < 0.35), None)

            # ---------------- camera
            target_zoom, target_pan = 1.0, 0.0
            for a, s, e in act_windows:
                p = (t - s) / max(e - s, 1e-3)
                if a == "zoom_in":
                    target_zoom = max(target_zoom, 1 + 0.22 * ease_in_out(p))
                elif a == "dramatic_zoom":
                    target_zoom = max(target_zoom, 1 + 0.55 * ease_out((t - s) / 0.35))
                elif a == "pan_left":
                    target_pan = -170 * ease_in_out(p)
                elif a == "pan_right":
                    target_pan = 170 * ease_in_out(p)
            if "zoom_in" in scene_acts:
                target_zoom = max(target_zoom, 1 + 0.15 * ease_in_out(t / max(sc["duration"], 1)))
            zoom = target_zoom if target_zoom >= zoom else zoom + (target_zoom - zoom) * 0.12
            pan_x += (target_pan - pan_x) * 0.18
            drift = 30 * math.sin(2 * math.pi * t / max(sc["duration"] * 1.6, 6))
            if focus_char:
                st_f = states[focus_char]
                tf = np.array(self._world_eye(focus_char, poses[focus_char])) + np.array([st_f.dx, st_f.dy]) * 0.6
            else:
                tf = np.array([W / 2, H * 0.45])
            focus += (tf - focus) * (0.35 if zoom > 1.3 else 0.12)
            k = min(1.0, (zoom - 1) / 0.5) * 0.7
            S = focus + (center - focus) * k
            shake = np.zeros(2)
            if "camera_shake" in acts:
                shake = rng.normal(0, 9, 2).clip(-18, 18)
            elif "fight" in acts:
                shake = rng.normal(0, 4, 2).clip(-8, 8)
            if recent_impact is not None:  # every landed attack shakes the camera
                decay = 1 - (t - recent_impact[0]) / 0.35
                shake = shake + rng.normal(0, 16 * decay, 2).clip(-28, 28)

            def layer(par_zoom: float, par_pan: float, par_shake: float):
                zl = 1 + (zoom - 1) * par_zoom
                off = np.array([(pan_x + drift) * par_pan, 0.0]) + shake * par_shake
                return zl, off

            self.speaker_screen_x = None
            if active_shot is not None:
                # ---------------- full-screen action shot (Ken Burns push-in + camera FX)
                shot_img = self.shots[active_shot[0]]
                p = (t - active_shot[1]) / max(active_shot[2] - active_shot[1], 1e-3)
                zs = (1 + 0.08 * ease_in_out(p)) * (1 + (zoom - 1) * 0.6)
                bh, bw = shot_img.shape[:2]
                M = np.array([[zs, 0, W / 2 - bw / 2 * zs + shake[0] * 1.3 + pan_x * 0.4],
                              [0, zs, H / 2 - bh / 2 * zs + shake[1] * 1.3]], np.float32)
                frame = cv2.warpAffine(shot_img, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                if t - active_shot[1] < 0.1:  # impact frame on entry
                    k_in = 1 - (t - active_shot[1]) / 0.1
                    frame = cv2.addWeighted(frame, 1 - 0.6 * k_in, np.full_like(frame, 255), 0.6 * k_in, 0)
            else:
                # ---------------- background
                zb, offb = layer(0.55, 0.45, 0.8)
                bh, bw = self.bg.shape[:2]
                ox, oy = (bw - W) / 2, (bh - H) / 2
                M = np.array([[zb, 0, (-ox - focus[0]) * zb + S[0] + offb[0]],
                              [0, zb, (-oy - focus[1]) * zb + S[1] + offb[1]]], np.float32)
                frame = cv2.warpAffine(self.bg, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)

                # ---------------- characters (rig motion, poses, afterimages)
                zc, offc = layer(1.0, 1.0, 1.0)
                # draw the attacker last so a lunge overlaps the opponent
                order = sorted(self.cast, key=lambda n: abs(states[n].dx))
                for name in order:
                    a = self.actors[name]
                    st = states[name]
                    if st.hidden:
                        continue
                    expr = exprs[name]
                    mouth = 0
                    if speaker == name:
                        mt = lines[speaking_idx].get("mouth") or []
                        mi = int((t - lines[speaking_idx]["start"]) * FPS)
                        mouth = mt[mi] if 0 <= mi < len(mt) else 0

                    def screen_anchor(s2) -> np.ndarray:
                        return (np.array([a["x"] + s2.dx, a["base_y"] + s2.dy]) - focus) * zc + S + offc

                    anchor = screen_anchor(st)
                    if name == focus_char:
                        self.speaker_screen_x = float(anchor[0])
                    kpose = (t - pose_changed[name]) / 0.2 if name in pose_changed else 1.0
                    layers = [(self._anim(name, poses[name]), min(1.0, max(kpose, 0.0)), 1.0)]
                    if kpose < 1.0:  # cross-fade from the old pose with a small anime "pop"
                        layers.insert(0, (self._anim(name, prev_pose[name]), 1.0 - kpose, 1.0))
                        layers[-1] = (layers[-1][0], kpose, 1.0 + 0.04 * (1 - ease_out(kpose)))
                    for li, (anim, opacity, pop) in enumerate(layers):
                        if opacity <= 0.01:
                            continue
                        spr = anim.sprite(expr, mouth, anim.blink_level(t, expr))
                        spr = anim.tilt_head(spr, st.head)
                        if st.tint_red > 0.01:
                            spr = spr.copy()
                            spr[..., :3] = (spr[..., :3] * (1 - st.tint_red) + np.array([40, 40, 255]) * st.tint_red).astype(np.uint8)
                        breath = anim.breathing_scale(t)
                        sx_total = zc * pop * st.sx
                        sy_total = zc * pop * st.sy * breath
                        img, (ax, ay) = transform_sprite(spr, sx_total, sy_total, st.rot, st.flip)
                        tx, ty = anim.tremor(t, expr)
                        if st.tremor > 0:
                            tx += int(rng.integers(-4, 5) * st.tremor)
                            ty += int(rng.integers(-3, 4) * st.tremor)
                        x0, y0 = int(anchor[0] - ax) + tx, int(anchor[1] - ay) + ty
                        top = li == len(layers) - 1
                        # afterimages (speed trail) during fast moves
                        if top and st.afterimage > 0.05:
                            ghost = img.copy()
                            ghost[..., :3] = (ghost[..., :3] * 0.45 + np.array([255, 200, 120]) * 0.55).astype(np.uint8)
                            for kk in (3, 2, 1):
                                past = screen_anchor(self.tracks[name].state(t - 0.035 * kk))
                                alpha_blend(frame, ghost, int(past[0] - ax), int(past[1] - ay),
                                            0.32 * st.afterimage * (1 - kk / 4) * opacity)
                        aura_on = top and (st.aura or ("aura_glow" in acts and (name == focus_char or "aura_glow" in scene_acts)))
                        if aura_on:
                            g = anim.glow_mask()
                            m = anim.GLOW_MARGIN
                            gimg, (gax, gay) = transform_sprite(g, zc * st.sx, zc * st.sy * breath, st.rot, st.flip,
                                                                pivot=(g.shape[1] / 2, g.shape[0] - m))
                            inten = 0.65 + 0.35 * math.sin(2 * math.pi * t * 1.6)
                            glow = (gimg[..., None] * a["glow_color"] * inten).clip(0, 255).astype(np.uint8)
                            additive_blend(frame, glow, int(anchor[0] - gax) + tx, int(anchor[1] - gay) + ty)
                        if x0 + img.shape[1] < 0 or x0 > W or y0 > H:
                            continue
                        alpha_blend(frame, img, x0, y0, opacity)

                # ---------------- attack impact burst at the target
                if recent_impact is not None and recent_impact[1] in self.actors and t - recent_impact[0] < 0.2:
                    tgt = recent_impact[1]
                    ex, ey = self._world_eye(tgt, poses[tgt])
                    st_t = states[tgt]
                    hit_pt = (np.array([ex + st_t.dx, ey + st_t.dy + 120]) - focus) * zc + S + offc
                    draw_impact_burst(frame, (float(hit_pt[0]), float(hit_pt[1])), (t - recent_impact[0]) / 0.2, self.seed)

            # ---------------- foreground particles
            zp, offp = layer(1.25, 1.5, 1.2)
            self.particles.draw(frame, t, (float(offp[0] - (focus[0] - S[0]) * 0.5), float(offp[1])), zp)

            # ---------------- VFX
            if "speed_lines" in acts:
                draw_speed_lines(frame, f, (float(S[0]), float(S[1])), self.seed)
            for a_name, s, e in act_windows:
                if a_name == "flash" and t - s < 0.25:
                    k2 = 1 - (t - s) / 0.25
                    frame[:] = cv2.addWeighted(frame, 1 - 0.85 * k2, np.full_like(frame, 255), 0.85 * k2, 0)
                    break
            # classic anime "impact frame": two inverted high-contrast frames when a hit lands
            if recent_impact is not None and active_shot is None and t - recent_impact[0] < 2.0 / FPS:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                inv = 255 - cv2.convertScaleAbs(gray, alpha=1.6, beta=-60)
                frame = cv2.merge([inv, inv, inv])
            if lb:
                frame[:lb] = 0
                frame[H - lb:] = 0

            # ---------------- subtitles
            if self.cfg.subtitles:
                for i, ln in enumerate(lines):
                    sub = self.subs[i]
                    if sub is None or not (ln["start"] <= t < ln["end"] + 0.15):
                        continue
                    op = min(1.0, (t - ln["start"]) / 0.12, (ln["end"] + 0.15 - t) / 0.12)
                    alpha_blend(frame, sub, (W - sub.shape[1]) // 2, H - sub.shape[0] - (lb // 2 if lb else 40), op)

            # ---------------- transitions
            fade = 1.0
            if self.fade_in and t < 0.4:
                fade = min(fade, t / 0.4)
            if self.fade_out and (sc["duration"] - t) < 0.4:
                fade = min(fade, max(0.0, (sc["duration"] - t) / 0.4))
            if fade < 1.0:
                frame = (frame.astype(np.float32) * fade).astype(np.uint8)
            yield frame


# ======================================================================================
# Chunk rendering (process-pool safe)
# ======================================================================================
def render_scene_chunk(job: Dict[str, Any]) -> str:
    out = Path(job["out_path"])
    if out.exists() and out.stat().st_size > 1000 and job.get("resume"):
        return str(out)
    cfg = RenderConfig(**job["config"])
    assets = AssetLibrary(job["assets_dir"], job["work_dir"])
    r = SceneRenderer(job["episode"], job["scene"], assets, cfg, job.get("fade_in", False), job.get("fade_out", False))
    tmp = out.with_suffix(".part.mp4")
    proc = open_video_pipe(tmp, cfg.width, cfg.height, cfg.crf, threads=cfg.threads)
    t0 = time.time()
    try:
        for frame in r.frames():
            proc.stdin.write(frame.tobytes())
    except BrokenPipeError:
        pass
    close_video_pipe(proc, f"scene {job['scene']['id']}")
    os.replace(tmp, out)
    dt = time.time() - t0
    log.info("Scene %s rendered: %d frames in %.1fs (%.1f fps)", job["scene"]["id"], job["scene"]["frames"], dt,
             job["scene"]["frames"] / max(dt, 1e-3))
    del r
    gc.collect()
    return str(out)


def render_episode_chunks(episode: Dict[str, Any], timeline: Dict[str, Any], assets_dir: str | Path,
                          work_dir: str | Path, config: RenderConfig, workers: int = 1, resume: bool = False) -> List[Path]:
    chunk_dir = Path(work_dir) / "chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    scenes = timeline["scenes"]
    jobs = []
    for i, sc in enumerate(scenes):
        jobs.append({"episode": episode, "scene": sc, "assets_dir": str(assets_dir), "work_dir": str(work_dir),
                     "config": asdict(config), "out_path": str(chunk_dir / f"scene_{i:04d}.mp4"),
                     "fade_in": i == 0, "fade_out": i == len(scenes) - 1, "resume": resume})
    results: Dict[int, str] = {}
    if workers <= 1:
        for i, job in enumerate(jobs):
            results[i] = render_scene_chunk(job)
            log.info("Progress: %d/%d scenes", i + 1, len(jobs))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(render_scene_chunk, job): i for i, job in enumerate(jobs)}
            for n, fut in enumerate(as_completed(futs), 1):
                results[futs[fut]] = fut.result()
                log.info("Progress: %d/%d scenes", n, len(jobs))
    return [Path(results[i]) for i in range(len(jobs))]


# ======================================================================================
# OP / ED visuals and thumbnail
# ======================================================================================
def render_theme_visual(kind: str, duration: float, episode: Dict[str, Any], assets: AssetLibrary,
                        out_path: str | Path, config: RenderConfig) -> Path:
    """Animated visual for audio-only OP/ED songs: parallax background, character line-up, title card or credits."""
    W, H = config.width, config.height
    scenes = episode["scenes"]
    bg_name = scenes[0]["bg"] if kind == "op" else scenes[-1]["bg"]
    bg = load_background(assets.background(bg_name), W, H, 1.3)
    names = list(episode["characters"].keys())[:4]
    char_h = int(H * 0.62)
    anims = [get_animator(n, assets.character(n, episode["characters"][n].get("image")), char_h, episode["characters"][n]) for n in names]
    card = make_title_card(episode) if kind == "op" else None
    credits = make_credits(episode) if kind == "ed" else None
    particles = ParticleField("sakura", 99 if kind == "op" else 77, W, H)
    n_frames = int(math.ceil(duration * FPS))
    proc = open_video_pipe(out_path, W, H, config.crf, threads=config.threads)
    lb = config.letterbox_px if config.letterbox else 0
    try:
        for f in range(n_frames):
            t = f / FPS
            p = t / max(duration, 1e-3)
            z = 1.0 + 0.12 * p
            bh, bw = bg.shape[:2]
            ox, oy = (bw - W) / 2, (bh - H) / 2
            px = -60 + 120 * p
            M = np.array([[z, 0, -ox * z - (z - 1) * W / 2 + px], [0, z, -oy * z - (z - 1) * H / 2]], np.float32)
            frame = cv2.warpAffine(bg, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            frame = (frame.astype(np.float32) * 0.8).astype(np.uint8)
            region_w = W * (1.0 if kind == "op" else 0.5)
            for i, anim in enumerate(anims):
                spr = anim.sprite("happy" if kind == "ed" else "neutral", 0, anim.blink_level(t))
                breath = anim.breathing_scale(t)
                sh, sw = spr.shape[:2]
                appear = ease_out((t - 0.6 * i) / 0.8)
                if appear <= 0:
                    continue
                nh = int(sh * breath)
                spr_s = cv2.resize(spr, (sw, nh), interpolation=cv2.INTER_LINEAR)
                cx = region_w * (i + 1) / (len(anims) + 1)
                x0 = int(cx - sw / 2)
                y0 = int(H + sh * 0.05 - nh + (1 - appear) * 120)
                alpha_blend(frame, spr_s, x0, y0, appear)
            particles.draw(frame, t, (0.0, 0.0), 1.0)
            if card is not None:
                a = min(ease_out((t - 1.5) / 0.8), ease_out((duration - 1.0 - t) / 0.8))
                if a > 0:
                    alpha_blend(frame, card, 0, 0, a)
            if credits is not None:
                travel = credits.shape[0] + H
                y = int(H - travel * p)
                alpha_blend(frame, credits, int(W * 0.55), y)
            if lb:
                frame[:lb] = 0
                frame[H - lb:] = 0
            fade = min(1.0, t / 0.6, (duration - t) / 0.8)
            if fade < 1:
                frame = (frame.astype(np.float32) * max(fade, 0)).astype(np.uint8)
            proc.stdin.write(frame.tobytes())
    except BrokenPipeError:
        pass
    close_video_pipe(proc, f"{kind} visual")
    return Path(out_path)


def make_thumbnail(episode: Dict[str, Any], timeline: Dict[str, Any], assets: AssetLibrary, out_jpg: str | Path) -> Path:
    """Pick the highest-action scene, grab a frame mid-way through its most intense line, add title text."""
    scenes = timeline["scenes"]
    best = max(scenes, key=lambda s: (s.get("short_score", 0), len(s["lines"])))
    target = 0
    for ln in best["lines"]:
        if set(ln["actions"]) & {"dramatic_zoom", "speed_lines", "aura_glow", "fight"}:
            target = int((ln["start"] + 0.45) * FPS)
            break
    else:
        target = best["frames"] // 2
    cfg = RenderConfig(letterbox=False, subtitles=False)
    r = SceneRenderer(episode, best, assets, cfg)
    frame = None
    for i, fr in enumerate(r.frames()):
        frame = fr
        if i >= min(target, best["frames"] - 1):
            break
    if frame is None:
        frame = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
    thumb = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
    shade = np.linspace(0.25, 1.0, 1280, dtype=np.float32)[None, :, None]
    thumb = (thumb.astype(np.float32) * np.clip(shade + 0.35, 0, 1)).astype(np.uint8)
    title = render_text_rgba(episode["title"].upper(), 84, fill=(255, 235, 59, 255), stroke_width=9, max_width=700, shadow=5)
    ep = render_text_rgba(f"EP {episode['episode_number']}", 64, fill=(255, 255, 255, 255), stroke_width=8)
    alpha_blend(thumb, pil_to_bgra(ep), 40, 40)
    alpha_blend(thumb, pil_to_bgra(title), 40, 720 - title.height - 50)
    cv2.imwrite(str(out_jpg), thumb, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return Path(out_jpg)
