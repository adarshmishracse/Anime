"""Single-image character animator.

From ONE base PNG per character this module:
  * detects eyes / eyebrows / mouth (MediaPipe Face Mesh -> anime LBP cascade -> Haar -> silhouette heuristic),
  * procedurally builds expression variants (neutral, angry, shocked, happy, smirk),
  * builds 3 mouth states (closed / half / wide) and 3 blink states (open / half / closed),
  * provides blink timing, breathing scale, shocked micro-tremor and an aura glow mask.

CLI debug:  python face_animator.py Hero.png --out debug_dir
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple

import cv2
import numpy as np

log = logging.getLogger("anime.face")

Box = Tuple[int, int, int, int]  # x, y, w, h
MOUTH_CLOSED, MOUTH_HALF, MOUTH_WIDE = 0, 1, 2
CASCADE_URL = "https://raw.githubusercontent.com/nagadomi/lbpcascade_animeface/master/lbpcascade_animeface.xml"
CASCADE_PATH = Path(os.environ.get("ANIME_CASCADE", Path(__file__).parent / "models" / "lbpcascade_animeface.xml"))

# MediaPipe Face Mesh landmark groups
MP_RIGHT_EYE = [33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246]
MP_LEFT_EYE = [362, 382, 381, 380, 374, 373, 390, 249, 263, 466, 388, 387, 386, 385, 384, 398]
MP_RIGHT_BROW = [70, 63, 105, 66, 107, 55, 65, 52, 53, 46]
MP_LEFT_BROW = [300, 293, 334, 296, 336, 285, 295, 282, 283, 276]
MP_LIPS = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185]


@dataclass
class FaceRegions:
    face: Box
    left_eye: Box   # image-left
    right_eye: Box  # image-right
    left_brow: Box
    right_brow: Box
    mouth: Box
    source: str = "heuristic"

    def as_dict(self) -> Dict[str, list]:
        return {k: list(getattr(self, k)) for k in ("face", "left_eye", "right_eye", "left_brow", "right_brow", "mouth")}


# ======================================================================================
# Loading
# ======================================================================================
def load_character_image(path: str | Path) -> np.ndarray:
    """Load as BGRA; auto-key a flat background when the PNG has no transparency."""
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise FileNotFoundError(f"Cannot read character image {path}")
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    if img.dtype != np.uint8:
        img = (img / 257).astype(np.uint8)
    if img[..., 3].min() == 255:
        img = _key_out_background(img)
    ys, xs = np.where(img[..., 3] > 10)
    if len(xs) == 0:
        raise ValueError(f"Character image {path} is fully transparent")
    return img[ys.min():ys.max() + 1, xs.min():xs.max() + 1].copy()


def _key_out_background(img: np.ndarray) -> np.ndarray:
    """Flood-fill a uniform border colour to transparency (for PNG/JPG without alpha)."""
    bgr = np.ascontiguousarray(img[..., :3])
    h, w = bgr.shape[:2]
    corners = np.array([bgr[0, 0], bgr[0, w - 1], bgr[h - 1, 0], bgr[h - 1, w - 1]], dtype=np.int32)
    if np.abs(corners - corners.mean(axis=0)).max() > 40:
        log.info("Image has no alpha and a non-uniform background; keeping full rectangle")
        return img
    mask = np.zeros((h + 2, w + 2), np.uint8)
    flags = 4 | cv2.FLOODFILL_MASK_ONLY | cv2.FLOODFILL_FIXED_RANGE | (255 << 8)
    for (x, y) in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
        if mask[y + 1, x + 1] == 0:
            cv2.floodFill(bgr.copy(), mask, (x, y), 0, (28, 28, 28), (28, 28, 28), flags)
    bg = mask[1:-1, 1:-1] > 0
    alpha = np.where(bg, 0, 255).astype(np.uint8)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
    out = img.copy()
    out[..., 3] = alpha
    return out


# ======================================================================================
# Detection
# ======================================================================================
def _clip_box(b: Tuple[float, float, float, float], W: int, H: int) -> Box:
    x, y, w, h = b
    x0 = int(max(0, min(W - 2, round(x))))
    y0 = int(max(0, min(H - 2, round(y))))
    x1 = int(max(x0 + 2, min(W, round(x + w))))
    y1 = int(max(y0 + 2, min(H, round(y + h))))
    return x0, y0, x1 - x0, y1 - y0


def _regions_from_face_rect(face: Box, W: int, H: int, source: str) -> FaceRegions:
    x, y, w, h = face
    ew, eh = 0.26 * w, 0.20 * h
    ecy = y + 0.53 * h
    bw, bh = 0.30 * w, 0.11 * h
    bcy = y + 0.34 * h
    mw, mh = 0.24 * w, 0.085 * h
    return FaceRegions(
        face=_clip_box((x, y, w, h), W, H),
        left_eye=_clip_box((x + 0.31 * w - ew / 2, ecy - eh / 2, ew, eh), W, H),
        right_eye=_clip_box((x + 0.69 * w - ew / 2, ecy - eh / 2, ew, eh), W, H),
        left_brow=_clip_box((x + 0.30 * w - bw / 2, bcy - bh / 2, bw, bh), W, H),
        right_brow=_clip_box((x + 0.70 * w - bw / 2, bcy - bh / 2, bw, bh), W, H),
        mouth=_clip_box((x + 0.5 * w - mw / 2, y + 0.83 * h - mh / 2, mw, mh), W, H),
        source=source,
    )


def _on_white(bgra: np.ndarray) -> np.ndarray:
    a = bgra[..., 3:4].astype(np.float32) / 255.0
    return (bgra[..., :3].astype(np.float32) * a + 255 * (1 - a)).astype(np.uint8)


def _detect_mediapipe(bgra: np.ndarray) -> Optional[FaceRegions]:
    try:
        import mediapipe as mp  # type: ignore

        face_mesh_mod = mp.solutions.face_mesh
    except Exception:  # noqa: BLE001
        return None
    H, W = bgra.shape[:2]
    rgb = cv2.cvtColor(_on_white(bgra), cv2.COLOR_BGR2RGB)
    try:
        with face_mesh_mod.FaceMesh(static_image_mode=True, max_num_faces=1, refine_landmarks=False,
                                    min_detection_confidence=0.35) as fm:
            res = fm.process(rgb)
    except Exception as exc:  # noqa: BLE001
        log.debug("MediaPipe failed: %s", exc)
        return None
    if not res.multi_face_landmarks:
        return None
    lm = res.multi_face_landmarks[0].landmark
    pts = np.array([[p.x * W, p.y * H] for p in lm], dtype=np.float32)

    def box(idx, pad_x=0.25, pad_y=0.5):
        p = pts[idx]
        x0, y0 = p.min(axis=0)
        x1, y1 = p.max(axis=0)
        w, h = x1 - x0, max(y1 - y0, (x1 - x0) * 0.35)
        cy = (y0 + y1) / 2
        return _clip_box((x0 - w * pad_x, cy - h * (0.5 + pad_y), w * (1 + 2 * pad_x), h * (1 + 2 * pad_y)), W, H)

    fx0, fy0 = pts.min(axis=0)
    fx1, fy1 = pts.max(axis=0)
    a, b = box(MP_RIGHT_EYE), box(MP_LEFT_EYE)  # subject-right eye is image-left
    ba, bb = box(MP_RIGHT_BROW, 0.1, 0.6), box(MP_LEFT_BROW, 0.1, 0.6)
    left_eye, right_eye = (a, b) if a[0] < b[0] else (b, a)
    left_brow, right_brow = (ba, bb) if ba[0] < bb[0] else (bb, ba)
    return FaceRegions(face=_clip_box((fx0, fy0, fx1 - fx0, fy1 - fy0), W, H), left_eye=left_eye,
                       right_eye=right_eye, left_brow=left_brow, right_brow=right_brow,
                       mouth=box(MP_LIPS, 0.12, 0.25), source="mediapipe")


def _ensure_cascade() -> Optional[Path]:
    if CASCADE_PATH.exists():
        return CASCADE_PATH
    if os.environ.get("ANIME_NO_DOWNLOAD"):
        return None
    try:
        CASCADE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(CASCADE_URL, timeout=15) as r:
            CASCADE_PATH.write_bytes(r.read())
        return CASCADE_PATH
    except Exception as exc:  # noqa: BLE001
        log.debug("Could not download anime cascade: %s", exc)
        return None


def _detect_cascade(bgra: np.ndarray, path: Path, source: str, min_frac: float = 0.08) -> Optional[FaceRegions]:
    clf = cv2.CascadeClassifier(str(path))
    if clf.empty():
        return None
    H, W = bgra.shape[:2]
    gray = cv2.equalizeHist(cv2.cvtColor(_on_white(bgra), cv2.COLOR_BGR2GRAY))
    min_side = int(max(24, min(W, H) * min_frac))
    faces = clf.detectMultiScale(gray, scaleFactor=1.08, minNeighbors=4, minSize=(min_side, min_side))
    if len(faces) == 0:
        return None
    # prefer the largest face in the upper part of the image
    faces = sorted(faces, key=lambda f: f[2] * f[3] * (1.3 if f[1] < H * 0.5 else 1.0), reverse=True)
    return _regions_from_face_rect(tuple(int(v) for v in faces[0]), W, H, source)


def _detect_heuristic(bgra: np.ndarray) -> FaceRegions:
    H, W = bgra.shape[:2]
    alpha = bgra[..., 3] > 40
    full_body = H / max(W, 1) > 1.7
    face_h = H * (0.15 if full_body else 0.36)
    face_top = H * (0.035 if full_body else 0.12)
    band = alpha[int(face_top):int(face_top + face_h)]
    cols = np.where(band.any(axis=0))[0]
    if len(cols):
        weights = band.sum(axis=0)[cols].astype(np.float64)
        cx = float((cols * weights).sum() / max(weights.sum(), 1))
        band_w = cols.max() - cols.min()
    else:
        cx, band_w = W / 2, W * 0.5
    face_w = min(face_h * 0.9, band_w * 0.8 if band_w > 0 else face_h)
    return _regions_from_face_rect((int(cx - face_w / 2), int(face_top), int(face_w), int(face_h)), W, H, "heuristic")


def detect_face_regions(bgra: np.ndarray, override: Optional[dict] = None) -> FaceRegions:
    H, W = bgra.shape[:2]
    if override:
        try:
            base = detect_face_regions(bgra, None)
            vals = base.as_dict()
            for k, v in override.items():
                if k in vals and isinstance(v, (list, tuple)) and len(v) == 4:
                    # values <= 1.0 are fractions of the image size
                    if all(float(x) <= 1.0 for x in v):
                        v = [v[0] * W, v[1] * H, v[2] * W, v[3] * H]
                    vals[k] = list(_clip_box(tuple(float(x) for x in v), W, H))
            return FaceRegions(**{k: tuple(v) for k, v in vals.items()}, source="override")
        except Exception as exc:  # noqa: BLE001
            log.warning("Invalid face override (%s); auto-detecting", exc)
    r = _detect_mediapipe(bgra)
    if r:
        return r
    cpath = _ensure_cascade()
    if cpath:
        r = _detect_cascade(bgra, cpath, "anime_cascade")
        if r:
            return r
    haar = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    if haar.exists():
        r = _detect_cascade(bgra, haar, "haar", 0.1)
        if r:
            return r
    return _detect_heuristic(bgra)


# ======================================================================================
# Drawing primitives
# ======================================================================================
def _expand(b: Box, fx: float, fy: float, W: int, H: int) -> Box:
    x, y, w, h = b
    return _clip_box((x - w * fx, y - h * fy, w * (1 + 2 * fx), h * (1 + 2 * fy)), W, H)


def _center(b: Box) -> Tuple[float, float]:
    return b[0] + b[2] / 2, b[1] + b[3] / 2


def _skin_color(img: np.ndarray, b: Box) -> np.ndarray:
    """Median of light, opaque pixels in a ring around a box (estimates local skin tone)."""
    H, W = img.shape[:2]
    outer = _expand(b, 0.45, 0.8, W, H)
    x, y, w, h = outer
    patch = img[y:y + h, x:x + w]
    ring = np.ones(patch.shape[:2], bool)
    ix, iy = b[0] - x, b[1] - y
    ring[max(iy, 0):iy + b[3], max(ix, 0):ix + b[2]] = False
    px = patch[ring]
    px = px[px[:, 3] > 200][:, :3]
    if len(px) < 10:
        return np.array([200, 215, 245], np.uint8)
    lum = px.astype(np.float32).mean(axis=1)
    light = px[lum >= np.percentile(lum, 55)]
    return np.median(light if len(light) else px, axis=0).astype(np.uint8)


def _feathered_ellipse(h: int, w: int, feather: float = 0.18, scale: float = 1.0) -> np.ndarray:
    m = np.zeros((h, w), np.float32)
    cv2.ellipse(m, (w // 2, h // 2), (max(1, int(w / 2 * scale)), max(1, int(h / 2 * scale))), 0, 0, 360, 1.0, -1)
    k = max(3, int(min(h, w) * feather) | 1)
    return cv2.GaussianBlur(m, (k, k), 0)


def _paint(img: np.ndarray, b: Box, color: np.ndarray, mask: np.ndarray) -> None:
    x, y, w, h = b
    region = img[y:y + h, x:x + w, :3].astype(np.float32)
    m = mask[..., None]
    img[y:y + h, x:x + w, :3] = (region * (1 - m) + color.astype(np.float32) * m).astype(np.uint8)


def _overlay(img: np.ndarray, overlay: np.ndarray, respect_alpha: bool = True) -> None:
    """Composite a BGRA overlay onto a BGRA sprite. If respect_alpha, stay inside the silhouette."""
    a = overlay[..., 3:4].astype(np.float32) / 255.0
    if respect_alpha:
        a = a * (img[..., 3:4].astype(np.float32) / 255.0)
    img[..., :3] = (overlay[..., :3].astype(np.float32) * a + img[..., :3].astype(np.float32) * (1 - a)).astype(np.uint8)
    if not respect_alpha:
        img[..., 3] = np.maximum(img[..., 3], overlay[..., 3])


# ======================================================================================
# Character animator
# ======================================================================================
@dataclass
class CharacterAnimator:
    name: str
    image_path: str
    target_height: int = 880
    face_override: Optional[dict] = None
    aura_color: Tuple[int, int, int] = (80, 180, 255)
    flip: bool = False
    base: np.ndarray = field(init=False, repr=False)
    regions: FaceRegions = field(init=False)
    _cache: Dict[Tuple[str, int, int], np.ndarray] = field(default_factory=dict, init=False, repr=False)
    _glow: Optional[np.ndarray] = field(default=None, init=False, repr=False)

    GLOW_MARGIN = 48

    def __post_init__(self) -> None:
        img = load_character_image(self.image_path)
        scale = self.target_height / img.shape[0]
        img = cv2.resize(img, (max(1, int(img.shape[1] * scale)), self.target_height),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        if self.flip:
            img = img[:, ::-1].copy()
        self.base = img
        sidecar = Path(self.image_path).with_suffix(".face.json")
        if not self.face_override and sidecar.exists():
            try:
                self.face_override = json.loads(sidecar.read_text())
            except (OSError, ValueError) as exc:
                log.warning("Ignoring invalid %s: %s", sidecar.name, exc)
        self.regions = detect_face_regions(img, self.face_override)
        # transparent margin so head tilts / rotations never clip at the sprite edges
        pad_t, pad_x = int(img.shape[0] * 0.08), int(img.shape[1] * 0.06)
        self.base = cv2.copyMakeBorder(img, pad_t, 0, pad_x, pad_x, cv2.BORDER_CONSTANT, value=(0, 0, 0, 0))
        r = self.regions

        def sh(b: Box) -> Box:
            return b[0] + pad_x, b[1] + pad_t, b[2], b[3]

        self.regions = FaceRegions(sh(r.face), sh(r.left_eye), sh(r.right_eye), sh(r.left_brow), sh(r.right_brow),
                                   sh(r.mouth), r.source)
        self._grid_cache: Dict[Tuple[int, int], Tuple[np.ndarray, np.ndarray]] = {}
        fx, fy, fw, fh = self.regions.face
        self.phase = (sum(ord(c) for c in self.name) % 97) / 97.0
        log.info("Character %s: %dx%d, face via %s at %s", self.name, img.shape[1], img.shape[0],
                 self.regions.source, self.regions.face)

    # ---------------------------------------------------------------- timing helpers
    def blink_level(self, t: float, expr: str = "neutral") -> int:
        """0 open, 1 half, 2 closed. Blink every 3.5 s lasting 0.15 s."""
        period = 3.5
        local = (t + self.phase * period) % period
        start = period - 0.15
        if local < start:
            return 0
        k = (local - start) / 0.15
        return 1 if (k < 0.33 or k > 0.66) else 2

    def breathing_scale(self, t: float) -> float:
        return 1.0 + 0.015 * math.sin(2 * math.pi * (t / 3.4 + self.phase))

    def tremor(self, t: float, expr: str) -> Tuple[int, int]:
        if expr != "shocked":
            return 0, 0
        n = int(t * 24)
        rng = np.random.default_rng(n * 7919 + int(self.phase * 1000))
        return int(rng.integers(-3, 4)), int(rng.integers(-2, 3))

    def tilt_head(self, sprite: np.ndarray, angle_deg: float) -> np.ndarray:
        """Live2D-style head tilt: rotate the head around the neck with a smooth falloff into the body."""
        if abs(angle_deg) < 0.25:
            return sprite
        fx, fy, fw, fh = self.regions.face
        H, W = sprite.shape[:2]
        px, py = fx + fw / 2.0, fy + fh * 1.02          # neck pivot (just under the chin)
        y1 = int(min(H, py + fh * 0.35))               # rows below this never move
        key = (y1, W)
        if key not in self._grid_cache:
            ys, xs = np.mgrid[0:y1, 0:W].astype(np.float32)
            self._grid_cache[key] = (xs, ys)
        xs, ys = self._grid_cache[key]
        w = np.clip((py + fh * 0.3 - ys) / (fh * 0.45), 0.0, 1.0)
        w = w * w * (3 - 2 * w)                        # smoothstep falloff around the neck
        th = np.float32(math.radians(angle_deg)) * w
        c, s = np.cos(th), np.sin(th)
        dx, dy = xs - px, ys - py
        map_x = (px + c * dx + s * dy).astype(np.float32)   # inverse rotation sampling
        map_y = (py - s * dx + c * dy).astype(np.float32)
        out = sprite.copy()
        out[:y1] = cv2.remap(sprite, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                             borderValue=(0, 0, 0, 0))
        return out

    @property
    def eye_anchor(self) -> Tuple[float, float]:
        """Mid-point between the eyes in sprite coordinates (for zooms)."""
        l, r = _center(self.regions.left_eye), _center(self.regions.right_eye)
        return (l[0] + r[0]) / 2, (l[1] + r[1]) / 2

    # ---------------------------------------------------------------- sprites
    def sprite(self, expr: str, mouth: int, blink: int) -> np.ndarray:
        key = (expr or "neutral", int(mouth), int(blink))
        s = self._cache.get(key)
        if s is None:
            if len(self._cache) >= 27:  # cap memory: 27 sprites x ~2 MB per pose
                self._cache.pop(next(iter(self._cache)))
            s = self._build_sprite(*key)
            self._cache[key] = s
        return s

    def glow_mask(self) -> np.ndarray:
        """Float32 alpha glow (padded by GLOW_MARGIN) derived from the silhouette."""
        if self._glow is None:
            m = self.GLOW_MARGIN
            a = self.base[..., 3]
            pad = cv2.copyMakeBorder(a, m, m, m, m, cv2.BORDER_CONSTANT, value=0)
            small = cv2.resize(pad, (pad.shape[1] // 4, pad.shape[0] // 4), interpolation=cv2.INTER_AREA)
            small = cv2.dilate(small, np.ones((5, 5), np.uint8))
            small = cv2.GaussianBlur(small, (0, 0), 5)
            glow = cv2.resize(small, (pad.shape[1], pad.shape[0]), interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
            glow = glow * (1.0 - pad.astype(np.float32) / 255.0 * 0.85)
            self._glow = glow
        return self._glow

    def _build_sprite(self, expr: str, mouth: int, blink: int) -> np.ndarray:
        img = self.base.copy()
        r = self.regions
        H, W = img.shape[:2]
        if expr == "shocked":
            for eb in (r.left_eye, r.right_eye):
                self._scale_patch(img, _expand(eb, 0.12, 0.12, W, H), 1.22)
        if blink:
            for eb in (r.left_eye, r.right_eye):
                eb2 = _expand(eb, 0.1, 0.15, W, H) if expr == "shocked" else eb
                self._blink(img, eb2, blink, happy=(expr == "happy" and blink == 2))
        if expr in ("angry", "shocked", "happy", "smirk"):
            self._brows(img, expr)
        if expr in ("happy", "smirk"):
            self._lip_corners(img, smirk=(expr == "smirk"))
        if mouth:
            self._open_mouth(img, mouth, expr)
        if expr == "angry":
            self._angry_shadow(img)
            self._anger_vein(img)
        elif expr == "shocked":
            self._stress_lines(img)
        elif expr in ("happy", "smirk"):
            self._blush(img, strength=0.42 if expr == "happy" else 0.28)
        return img

    # ---------------------------------------------------------------- effects
    def _scale_patch(self, img: np.ndarray, b: Box, s: float) -> None:
        x, y, w, h = b
        patch = img[y:y + h, x:x + w].copy()
        big = cv2.resize(patch, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC)
        oy, ox = (big.shape[0] - h) // 2, (big.shape[1] - w) // 2
        big = big[oy:oy + h, ox:ox + w]
        m = _feathered_ellipse(h, w, 0.25, 0.98)[..., None]
        img[y:y + h, x:x + w] = (big.astype(np.float32) * m + patch.astype(np.float32) * (1 - m)).astype(np.uint8)

    def _blink(self, img: np.ndarray, b: Box, level: int, happy: bool = False) -> None:
        x, y, w, h = b
        skin = _skin_color(img, b)
        original = img[y:y + h, x:x + w, :3].copy()
        mask = _feathered_ellipse(h, w, 0.2, 1.05)
        _paint(img, b, skin, mask)
        line_col = (40, 30, 45)
        th = max(2, int(h * 0.09))
        if level == 1:
            nh = max(2, int(h * 0.5))
            squashed = cv2.resize(original, (w, nh), interpolation=cv2.INTER_AREA)
            sm = _feathered_ellipse(nh, w, 0.2, 1.0)[..., None]
            region = img[y + h - nh:y + h, x:x + w, :3].astype(np.float32)
            img[y + h - nh:y + h, x:x + w, :3] = (squashed * sm + region * (1 - sm)).astype(np.uint8)
            cv2.ellipse(img, (x + w // 2, y + h - nh + th), (int(w * 0.46), max(2, int(h * 0.12))), 0, 180, 360,
                        (*line_col, 255), th, cv2.LINE_AA)
        else:
            cy = y + int(h * 0.62)
            if happy:  # ^ ^ closed happy eyes
                cv2.ellipse(img, (x + w // 2, cy), (int(w * 0.4), int(h * 0.28)), 0, 180, 360, (*line_col, 255), th, cv2.LINE_AA)
            else:
                cv2.ellipse(img, (x + w // 2, cy - int(h * 0.08)), (int(w * 0.44), int(h * 0.16)), 0, 0, 180,
                            (*line_col, 255), th, cv2.LINE_AA)
                lash_x = x + int(w * 0.92) if x + w / 2 > img.shape[1] / 2 else x + int(w * 0.08)
                cv2.line(img, (lash_x, cy - int(h * 0.05)), (lash_x + (6 if lash_x > x + w / 2 else -6), cy - int(h * 0.18)),
                         (*line_col, 255), max(1, th - 1), cv2.LINE_AA)

    def _brows(self, img: np.ndarray, expr: str) -> None:
        H, W = img.shape[:2]
        fh = self.regions.face[3]
        for side, b in (("L", self.regions.left_brow), ("R", self.regions.right_brow)):
            x, y, w, h = b
            patch = img[y:y + h, x:x + w].copy()
            gray = cv2.cvtColor(patch[..., :3], cv2.COLOR_BGR2GRAY).astype(np.float32)
            opaque = patch[..., 3] > 150
            thresh = min(np.percentile(gray[opaque], 25) if opaque.any() else 0, 120)
            mask = ((gray <= thresh) & opaque).astype(np.uint8) * 255
            if expr == "angry":
                angle, dy = (-14 if side == "L" else 14), int(fh * 0.035)
            elif expr == "shocked":
                angle, dy = (8 if side == "L" else -8), -int(fh * 0.05)
            elif expr == "happy":
                angle, dy = (5 if side == "L" else -5), -int(fh * 0.02)
            else:  # smirk: one brow raised
                angle, dy = (0, 0) if side == "L" else (-6, -int(fh * 0.03))
            if angle == 0 and dy == 0:
                continue
            coverage = mask.mean() / 255.0
            pad = int(max(w, h) * 0.5)
            bx, by, bw, bh = _clip_box((x - pad, y - pad, w + 2 * pad, h + 2 * pad), W, H)
            if 0.02 < coverage < 0.7:
                layer = np.zeros((bh, bw, 4), np.uint8)
                ox, oy = x - bx, y - by
                layer[oy:oy + h, ox:ox + w, :3] = patch[..., :3]
                layer[oy:oy + h, ox:ox + w, 3] = mask
                inp = cv2.inpaint(np.ascontiguousarray(img[y:y + h, x:x + w, :3]), cv2.dilate(mask, np.ones((3, 3), np.uint8)),
                                  4, cv2.INPAINT_TELEA)
                img[y:y + h, x:x + w, :3] = inp
                M = cv2.getRotationMatrix2D((ox + w / 2, oy + h / 2), angle, 1.0)
                M[1, 2] += dy
                moved = cv2.warpAffine(layer, M, (bw, bh), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0, 0))
                region = img[by:by + bh, bx:bx + bw]
                a = moved[..., 3:4].astype(np.float32) / 255.0
                region[..., :3] = (moved[..., :3] * a + region[..., :3] * (1 - a)).astype(np.uint8)
            else:
                # synthesize a tapered brow stroke
                cx, cy = x + w / 2, y + h / 2 + dy
                half = w * 0.45
                rad = math.radians(-angle)
                dxv, dyv = math.cos(rad) * half, math.sin(rad) * half
                inner_is_right = side == "L"
                thick_end = (cx + dxv, cy + dyv) if inner_is_right else (cx - dxv, cy - dyv)
                thin_end = (cx - dxv, cy - dyv) if inner_is_right else (cx + dxv, cy + dyv)
                t = max(3, h * 0.35)
                pts = np.array([[thin_end[0], thin_end[1] - 1], [thick_end[0], thick_end[1] - t / 2],
                                [thick_end[0], thick_end[1] + t / 2], [thin_end[0], thin_end[1] + 1]], np.int32)
                cv2.fillPoly(img, [pts], (35, 30, 40, 255), cv2.LINE_AA)

    def _lip_corners(self, img: np.ndarray, smirk: bool) -> None:
        H, W = img.shape[:2]
        mb = self.regions.mouth
        b = _expand(mb, 0.6, 1.5, W, H)
        x, y, w, h = b
        mcx, mcy = _center(mb)
        half = mb[2] / 2
        amp = max(2.0, mb[3] * 0.7)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        gx, gy = xx + x, yy + y
        dxn = (gx - mcx) / max(half, 1)
        fall_y = np.exp(-((gy - mcy) / max(mb[3] * 1.6, 1)) ** 2)
        fall_x = np.clip(1.6 - np.abs(dxn), 0, 1)
        shift = amp * np.clip(dxn ** 2, 0, 1.4) * fall_y * fall_x
        if smirk:
            shift = shift * (dxn > 0)
        map_x = xx
        map_y = (yy + shift).astype(np.float32)
        patch = np.ascontiguousarray(img[y:y + h, x:x + w])
        img[y:y + h, x:x + w] = cv2.remap(patch, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    def _open_mouth(self, img: np.ndarray, state: int, expr: str) -> None:
        H, W = img.shape[:2]
        mb = self.regions.mouth
        erase = _expand(mb, 0.15, 0.5, W, H)
        skin = _skin_color(img, erase)
        _paint(img, erase, skin, _feathered_ellipse(erase[3], erase[2], 0.3, 1.0))
        mcx, mcy = _center(mb)
        mw = mb[2]
        if state == MOUTH_HALF:
            ax, ay = mw * 0.32, mw * 0.16
        else:
            ax, ay = mw * 0.40, mw * 0.32
        if expr == "happy":
            ax *= 1.12
        cy = mcy + ay * 0.25
        size_w, size_h = int(ax * 2 + 8), int(ay * 2 + 8)
        layer = np.zeros((size_h, size_w, 4), np.uint8)
        c = (size_w // 2, size_h // 2)
        axes = (max(2, int(ax)), max(2, int(ay)))
        start = 0 if expr != "happy" else 0
        cv2.ellipse(layer, c, axes, 0, start, 360, (45, 25, 120, 255), -1, cv2.LINE_AA)
        # interior shading: darker top
        grad = np.linspace(0.45, 1.0, size_h, dtype=np.float32)[:, None, None]
        layer[..., :3] = (layer[..., :3] * grad).astype(np.uint8)
        # tongue
        tongue = np.zeros_like(layer)
        cv2.ellipse(tongue, (c[0], c[1] + int(ay * 0.75)), (int(ax * 0.65), int(ay * 0.55)), 0, 0, 360,
                    (120, 115, 225, 255), -1, cv2.LINE_AA)
        tongue[..., 3] = np.minimum(tongue[..., 3], layer[..., 3])
        ta = tongue[..., 3:4].astype(np.float32) / 255.0
        layer[..., :3] = (tongue[..., :3] * ta + layer[..., :3] * (1 - ta)).astype(np.uint8)
        if state == MOUTH_WIDE:  # upper teeth
            teeth = np.zeros_like(layer)
            cv2.ellipse(teeth, (c[0], c[1] - int(ay * 0.95)), (int(ax * 0.78), int(ay * 0.28)), 0, 0, 360,
                        (250, 250, 255, 255), -1, cv2.LINE_AA)
            teeth[..., 3] = np.minimum(teeth[..., 3], layer[..., 3])
            tta = teeth[..., 3:4].astype(np.float32) / 255.0
            layer[..., :3] = (teeth[..., :3] * tta + layer[..., :3] * (1 - tta)).astype(np.uint8)
        cv2.ellipse(layer, c, axes, 0, 0, 360, (30, 20, 45, 255), max(2, int(mw * 0.045)), cv2.LINE_AA)
        x0, y0 = int(mcx - size_w / 2), int(cy - size_h / 2)
        x1, y1 = max(x0, 0), max(y0, 0)
        x2, y2 = min(x0 + size_w, W), min(y0 + size_h, H)
        if x2 <= x1 or y2 <= y1:
            return
        sub = layer[y1 - y0:y2 - y0, x1 - x0:x2 - x0]
        a = sub[..., 3:4].astype(np.float32) / 255.0
        reg = img[y1:y2, x1:x2]
        reg[..., :3] = (sub[..., :3] * a + reg[..., :3] * (1 - a)).astype(np.uint8)

    def _angry_shadow(self, img: np.ndarray) -> None:
        H, W = img.shape[:2]
        ov = np.zeros_like(img)
        for eb, bb in ((self.regions.left_eye, self.regions.left_brow), (self.regions.right_eye, self.regions.right_brow)):
            top = min(bb[1], eb[1])
            x0, x1 = min(eb[0], bb[0]), max(eb[0] + eb[2], bb[0] + bb[2])
            y1 = eb[1] + int(eb[3] * 0.55)
            x0, x1, top, y1 = max(0, x0), min(W, x1), max(0, top), min(H, y1)
            if y1 - top < 2 or x1 - x0 < 2:
                continue
            grad = np.linspace(0.6, 0.0, y1 - top, dtype=np.float32)[:, None]
            hmask = _feathered_ellipse(y1 - top, x1 - x0, 0.35, 1.15)
            a = (grad * hmask * 255).astype(np.uint8)
            ov[top:y1, x0:x1, 0], ov[top:y1, x0:x1, 1], ov[top:y1, x0:x1, 2] = 35, 15, 95
            ov[top:y1, x0:x1, 3] = np.maximum(ov[top:y1, x0:x1, 3], a)
        _overlay(img, ov, respect_alpha=True)

    def _anger_vein(self, img: np.ndarray) -> None:
        fx, fy, fw, fh = self.regions.face
        H, W = img.shape[:2]
        size = int(max(18, fw * 0.17))
        cx = int(min(W - size, fx + fw * 0.86))
        cy = int(max(size, fy + fh * 0.1))
        ov = np.zeros_like(img)
        r = size // 2
        g = int(size * 0.17)
        for col, th in (((20, 10, 90, 255), max(3, size // 6)), ((40, 40, 235, 255), max(2, size // 10))):
            for sx, sy, a0 in ((-1, -1, 0), (1, -1, 90), (1, 1, 180), (-1, 1, 270)):
                center = (cx + sx * (r + g), cy + sy * (r + g))
                cv2.ellipse(ov, center, (r, r), a0, 0, 90, col, th, cv2.LINE_AA)
        _overlay(img, ov, respect_alpha=False)

    def _stress_lines(self, img: np.ndarray) -> None:
        fx, fy, fw, fh = self.regions.face
        H, W = img.shape[:2]
        eye_top = min(self.regions.left_eye[1], self.regions.right_eye[1])
        top = max(0, fy - int(fh * 0.05))
        bottom = max(top + 4, eye_top - int(fh * 0.02))
        ov = np.zeros_like(img)
        # blue tint
        tint_h = bottom - top
        x0, x1 = max(0, fx), min(W, fx + fw)
        if tint_h > 2 and x1 > x0:
            grad = np.linspace(0.35, 0.0, tint_h, dtype=np.float32)[:, None] * _feathered_ellipse(tint_h * 2, x1 - x0, 0.3, 0.95)[tint_h // 2:tint_h // 2 + tint_h]
            ov[top:bottom, x0:x1, 0], ov[top:bottom, x0:x1, 1], ov[top:bottom, x0:x1, 2] = 140, 60, 25
            ov[top:bottom, x0:x1, 3] = (grad * 255).astype(np.uint8)
        _overlay(img, ov, respect_alpha=True)
        lines = np.zeros_like(img)
        rng = np.random.default_rng(len(self.name) * 31)
        n = 9
        for i in range(n):
            lx = int(fx + fw * (0.2 + 0.6 * i / (n - 1)))
            length = int((bottom - top) * rng.uniform(0.55, 1.0))
            for k in range(length):
                a = int(255 * (1 - k / max(length, 1)) * 0.9)
                cv2.line(lines, (lx, top + k), (lx, top + k + 1), (120, 40, 10, a), max(2, fw // 70))
        _overlay(img, lines, respect_alpha=True)

    def _blush(self, img: np.ndarray, strength: float) -> None:
        H, W = img.shape[:2]
        ov = np.zeros_like(img)
        for eb in (self.regions.left_eye, self.regions.right_eye):
            cx, cy = _center(eb)
            cy += eb[3] * 0.95
            ax, ay = int(eb[2] * 0.45), max(2, int(eb[3] * 0.22))
            cv2.ellipse(ov, (int(cx), int(cy)), (ax, ay), 0, 0, 360, (170, 140, 255, int(255 * strength)), -1, cv2.LINE_AA)
            for k in (-1, 0, 1):  # anime blush hatch strokes
                sx = int(cx + k * ax * 0.45)
                cv2.line(ov, (sx - ay // 2, int(cy + ay * 0.5)), (sx + ay // 2, int(cy - ay * 0.5)),
                         (120, 90, 235, int(255 * min(1, strength * 1.6))), max(1, ay // 3), cv2.LINE_AA)
        k = max(3, int(self.regions.face[2] * 0.04) | 1)
        ov[..., 3] = cv2.GaussianBlur(ov[..., 3], (k, k), 0)
        _overlay(img, ov, respect_alpha=True)

    # ---------------------------------------------------------------- debug
    def debug_sheet(self, out_dir: str | Path) -> None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        dbg = _on_white(self.base).copy()
        for name, col in (("face", (0, 255, 0)), ("left_eye", (255, 0, 0)), ("right_eye", (255, 0, 0)),
                          ("left_brow", (0, 200, 255)), ("right_brow", (0, 200, 255)), ("mouth", (0, 0, 255))):
            x, y, w, h = getattr(self.regions, name)
            cv2.rectangle(dbg, (x, y), (x + w, y + h), col, 2)
        cv2.imwrite(str(out / f"{self.name}_regions.png"), dbg)
        tiles = []
        for expr in ("neutral", "angry", "shocked", "happy", "smirk"):
            row = [_on_white(self.sprite(expr, m, b)) for m, b in ((0, 0), (1, 0), (2, 0), (0, 2))]
            tiles.append(np.hstack(row))
        sheet = np.vstack(tiles)
        scale = 1600 / sheet.shape[1]
        sheet = cv2.resize(sheet, (1600, int(sheet.shape[0] * scale)), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(out / f"{self.name}_expressions.png"), sheet)


def make_placeholder_character(name: str, out_path: str | Path, color: Tuple[int, int, int] = (90, 120, 200)) -> Path:
    """Procedural anime-style bust used when a character PNG is missing (keeps the pipeline running)."""
    W, H = 700, 1000
    img = np.zeros((H, W, 4), np.uint8)
    seed = sum(ord(c) for c in name)
    rng = np.random.default_rng(seed)
    hair = tuple(int(v) for v in rng.integers(20, 200, 3))
    skin = (190, 210, 250)
    cv2.ellipse(img, (W // 2, 1000), (300, 260), 0, 180, 360, (*color, 255), -1, cv2.LINE_AA)  # shoulders
    cv2.rectangle(img, (W // 2 - 55, 560), (W // 2 + 55, 760), (*skin, 255), -1)  # neck
    cv2.ellipse(img, (W // 2, 210), (230, 200), 0, 0, 360, (*hair, 255), -1, cv2.LINE_AA)  # hair back
    cv2.ellipse(img, (W // 2, 400), (175, 215), 0, 0, 360, (*skin, 255), -1, cv2.LINE_AA)  # face
    for dx in (-1, 1):
        ex = W // 2 + dx * 72
        cv2.ellipse(img, (ex, 410), (42, 52), 0, 0, 360, (255, 255, 255, 255), -1, cv2.LINE_AA)
        cv2.ellipse(img, (ex, 418), (28, 40), 0, 0, 360, (*hair, 255), -1, cv2.LINE_AA)
        cv2.circle(img, (ex - 9, 400), 9, (255, 255, 255, 255), -1, cv2.LINE_AA)
        cv2.line(img, (ex - 44, 345 - dx * 0), (ex + 44, 340), (40, 30, 40, 255), 9, cv2.LINE_AA)
    cv2.line(img, (W // 2 - 22, 530), (W // 2 + 22, 530), (40, 30, 60, 255), 5, cv2.LINE_AA)
    pts = np.array([[W // 2 - 190, 300], [W // 2 - 120, 140], [W // 2 - 20, 260], [W // 2 + 40, 130],
                    [W // 2 + 110, 250], [W // 2 + 190, 300], [W // 2 + 200, 120], [W // 2 - 200, 120]], np.int32)
    cv2.fillPoly(img, [pts], (*hair, 255), cv2.LINE_AA)  # fringe
    cv2.imwrite(str(out_path), img)
    # exact face regions as fractions of the alpha-cropped image (sidecar read by CharacterAnimator)
    ys, xs = np.where(img[..., 3] > 10)
    ox, oy, cw, ch = xs.min(), ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1

    def frac(x, y, w, h):
        return [round((x - ox) / cw, 4), round((y - oy) / ch, 4), round(w / cw, 4), round(h / ch, 4)]

    regions = {
        "face": frac(W // 2 - 175, 185, 350, 430),
        "left_eye": frac(W // 2 - 72 - 46, 356, 92, 112), "right_eye": frac(W // 2 + 72 - 46, 356, 92, 112),
        "left_brow": frac(W // 2 - 72 - 50, 326, 100, 32), "right_brow": frac(W // 2 + 72 - 50, 322, 100, 32),
        "mouth": frac(W // 2 - 36, 518, 72, 24),
    }
    Path(out_path).with_suffix(".face.json").write_text(json.dumps(regions))
    return Path(out_path)


def main() -> None:
    ap = argparse.ArgumentParser(description="Preview face detection and expression sprites for a character PNG")
    ap.add_argument("image")
    ap.add_argument("--out", default="face_debug")
    ap.add_argument("--height", type=int, default=880)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    anim = CharacterAnimator(Path(args.image).stem, args.image, args.height)
    anim.debug_sheet(args.out)
    print(f"Detected via {anim.regions.source}: {anim.regions.as_dict()}")
    print(f"Wrote {args.out}/{anim.name}_regions.png and {anim.name}_expressions.png")


if __name__ == "__main__":
    main()
