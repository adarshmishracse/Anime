"""Shared helpers: constants, logging, FFmpeg wrappers, fonts, emoji-aware text rendering, blending."""
from __future__ import annotations

import functools
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH = 1920
HEIGHT = 1080
FPS = 24
AUDIO_SR = 44100
SHORT_W = 1080
SHORT_H = 1920

log = logging.getLogger("anime")


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


# --------------------------------------------------------------------------------------
# FFmpeg
# --------------------------------------------------------------------------------------
@functools.lru_cache(maxsize=1)
def ffmpeg_bin() -> str:
    env = os.environ.get("FFMPEG_BINARY")
    if env and Path(env).exists():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:  # optional local fallback (pip install imageio-ffmpeg)
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError("FFmpeg not found. Install it (apt-get install ffmpeg) or set FFMPEG_BINARY.")


def run_ffmpeg(args: Sequence[str], desc: str = "ffmpeg", cwd: Optional[str] = None) -> None:
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", *[str(a) for a in args]]
    log.debug("FFmpeg [%s]: %s", desc, " ".join(cmd))
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace")[-3000:]
        raise RuntimeError(f"FFmpeg failed during '{desc}' (exit {proc.returncode}):\n{tail}")


def media_duration(path: str | Path) -> float:
    """Duration in seconds, parsed from `ffmpeg -i` (no ffprobe needed)."""
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr.decode("utf-8", "replace"))
    if not m:
        raise RuntimeError(f"Could not read duration of {path}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def has_video_stream(path: str | Path) -> bool:
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    text = proc.stderr.decode("utf-8", "replace")
    for line in text.splitlines():
        if "Stream #" in line and "Video:" in line and "attached pic" not in line and "mjpeg" not in line.lower():
            return True
    return False


def x264_args(crf: int = 21) -> List[str]:
    """Identical encoder settings for every segment so `-c copy` concat is always valid."""
    return [
        "-c:v", "libx264", "-preset", os.environ.get("X264_PRESET", "veryfast"), "-tune", "animation",
        "-crf", str(crf), "-maxrate", "3500k", "-bufsize", "7000k",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1",
        "-g", str(FPS * 2), "-keyint_min", str(FPS), "-sc_threshold", "0", "-r", str(FPS),
    ]


def aac_args() -> List[str]:
    return ["-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_SR), "-ac", "2"]


def open_video_pipe(out_path: str | Path, width: int, height: int, crf: int = 21,
                    audio_path: Optional[str] = None, audio_offset: float = 0.0,
                    duration: Optional[float] = None, threads: int = 0) -> subprocess.Popen:
    """Start an FFmpeg process reading raw BGR24 frames from stdin."""
    args = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}", "-r", str(FPS), "-i", "-"]
    if audio_path:
        args += ["-ss", f"{audio_offset:.3f}"]
        if duration:
            args += ["-t", f"{duration:.3f}"]
        args += ["-i", str(audio_path)]
    args += x264_args(crf)
    if threads:
        args += ["-threads", str(threads)]
    if audio_path:
        args += aac_args() + ["-map", "0:v:0", "-map", "1:a:0", "-shortest"]
    else:
        args += ["-an"]
    args += ["-movflags", "+faststart", str(out_path)]
    return subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE)


def close_video_pipe(proc: subprocess.Popen, desc: str) -> None:
    assert proc.stdin is not None
    try:
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"FFmpeg encoder failed for {desc} (exit {code}):\n{err[-3000:]}")


def concat_copy(parts: Iterable[str | Path], out_path: str | Path, work_dir: str | Path) -> None:
    """Lossless concat with the concat demuxer (-c copy)."""
    list_file = Path(work_dir) / f"concat_{Path(out_path).stem}.txt"
    with open(list_file, "w", encoding="utf-8") as fh:
        for p in parts:
            safe = str(Path(p).resolve()).replace("\\", "/").replace("'", "'\\''")
            fh.write(f"file '{safe}'\n")
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy",
                "-movflags", "+faststart", str(out_path)], f"concat {Path(out_path).name}")


# --------------------------------------------------------------------------------------
# Fonts & text
# --------------------------------------------------------------------------------------
BOLD_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
]
DEVANAGARI_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagariUI-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
    "C:/Windows/Fonts/NirmalaB.ttf",
    "C:/Windows/Fonts/Nirmala.ttc",
    "C:/Windows/Fonts/Nirmala.ttf",
    "/System/Library/Fonts/Supplemental/Devanagari Sangam MN.ttc",
]
DEVANAGARI_RE = re.compile("[\u0900-\u097F]")
EMOJI_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
    "C:/Windows/Fonts/seguiemj.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
]

EMOJI_RE = re.compile(
    "([\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]"
    "(?:[\uFE0F\u200D\U0001F3FB-\U0001F3FF]|[\U0001F000-\U0001FAFF\u2600-\u27BF])*)"
)


@functools.lru_cache(maxsize=1)
def bold_font_path() -> Optional[str]:
    env = os.environ.get("ANIME_FONT")
    if env and Path(env).exists():
        return env
    here = Path(__file__).parent / "fonts"
    if here.exists():
        for f in sorted(here.glob("*.tt[fc]")) + sorted(here.glob("*.otf")):
            return str(f)
    for c in BOLD_FONT_CANDIDATES:
        if Path(c).exists():
            return c
    return None


@functools.lru_cache(maxsize=1)
def devanagari_font_path() -> Optional[str]:
    env = os.environ.get("ANIME_FONT_HINDI")
    if env and Path(env).exists():
        return env
    for c in DEVANAGARI_FONT_CANDIDATES:
        if Path(c).exists():
            return c
    return None


@functools.lru_cache(maxsize=64)
def get_font(size: int, devanagari: bool = False) -> ImageFont.FreeTypeFont:
    """Bold UI font. devanagari=True picks a Hindi-capable font (Noto Sans Devanagari covers Latin too)."""
    if devanagari:
        dpath = devanagari_font_path()
        if dpath:
            return ImageFont.truetype(dpath, size)
        log.warning("No Devanagari font found; Hindi text may render as boxes (install fonts-noto-core)")
    path = bold_font_path()
    if path:
        return ImageFont.truetype(path, size)
    log.warning("No TTF font found; using Pillow default font")
    return ImageFont.load_default(size=size)


@functools.lru_cache(maxsize=1)
def _emoji_font() -> Optional[Tuple[ImageFont.FreeTypeFont, int]]:
    for c in EMOJI_FONT_CANDIDATES:
        if not Path(c).exists():
            continue
        for size in (109, 96, 72, 64):  # Noto Color Emoji is a bitmap font that only loads at 109
            try:
                return ImageFont.truetype(c, size), size
            except OSError:
                continue
    return None


@functools.lru_cache(maxsize=256)
def emoji_image(seq: str, size: int) -> Optional[Image.Image]:
    ef = _emoji_font()
    if ef is None:
        return None
    font, native = ef
    canvas = Image.new("RGBA", (native * 3, native * 2), (0, 0, 0, 0))
    try:
        ImageDraw.Draw(canvas).text((native // 2, native // 4), seq, font=font, embedded_color=True)
    except Exception:  # noqa: BLE001
        return None
    bbox = canvas.getbbox()
    if not bbox:
        return None
    img = canvas.crop(bbox)
    scale = size / max(img.height, 1)
    return img.resize((max(1, int(img.width * scale)), size), Image.LANCZOS)


def split_emoji_runs(text: str) -> List[Tuple[bool, str]]:
    runs: List[Tuple[bool, str]] = []
    pos = 0
    for m in EMOJI_RE.finditer(text):
        if m.start() > pos:
            runs.append((False, text[pos:m.start()]))
        runs.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        runs.append((False, text[pos:]))
    return runs


def _run_width(font: ImageFont.FreeTypeFont, runs: List[Tuple[bool, str]], size: int) -> float:
    w = 0.0
    for is_emoji, s in runs:
        if is_emoji:
            img = emoji_image(s, size)
            w += (img.width + size * 0.08) if img else 0
        else:
            w += font.getlength(s)
    return w


def wrap_text(text: str, font: ImageFont.FreeTypeFont, size: int, max_width: Optional[int]) -> List[str]:
    lines: List[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split(" ")
        if not max_width:
            lines.append(paragraph)
            continue
        cur = ""
        for w in words:
            cand = (cur + " " + w).strip()
            if cur and _run_width(font, split_emoji_runs(cand), size) > max_width:
                lines.append(cur)
                cur = w
            else:
                cur = cand
        lines.append(cur)
    return lines


def render_text_rgba(text: str, size: int, fill=(255, 255, 255, 255), stroke_fill=(0, 0, 0, 255),
                     stroke_width: int = 6, max_width: Optional[int] = None, line_spacing: float = 1.18,
                     shadow: int = 0) -> Image.Image:
    """Render (multi-line, emoji- and Hindi-aware) outlined text into a tight RGBA image."""
    font = get_font(size, devanagari=bool(DEVANAGARI_RE.search(text)))
    lines = wrap_text(text, font, size, max_width)
    line_h = int(size * line_spacing)
    widths = [_run_width(font, split_emoji_runs(l), size) for l in lines]
    pad = stroke_width + shadow + 4
    W = int(max(widths + [1]) + pad * 2)
    H = int(line_h * len(lines) + pad * 2 + size * 0.25)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        x = pad + (W - 2 * pad - widths[i]) / 2
        y = pad + i * line_h
        for is_emoji, s in split_emoji_runs(line):
            if is_emoji:
                e = emoji_image(s, size)
                if e is not None:
                    img.alpha_composite(e, (int(x), int(y + size * 0.05)))
                    x += e.width + size * 0.08
                continue
            if shadow:
                draw.text((x + shadow, y + shadow), s, font=font, fill=(0, 0, 0, 160),
                          stroke_width=stroke_width, stroke_fill=(0, 0, 0, 160))
            draw.text((x, y), s, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)
            x += font.getlength(s)
    bbox = img.getbbox()
    return img.crop(bbox) if bbox else img


def pil_to_bgra(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img.convert("RGBA"))
    return arr[..., [2, 1, 0, 3]].copy()


def hex_to_bgr(hex_color: str, default=(255, 200, 80)) -> Tuple[int, int, int]:
    try:
        h = hex_color.strip().lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return b, g, r
    except Exception:  # noqa: BLE001
        return default


# --------------------------------------------------------------------------------------
# Compositing
# --------------------------------------------------------------------------------------
def alpha_blend(dst: np.ndarray, src_bgra: np.ndarray, x: int, y: int, opacity: float = 1.0) -> None:
    """In-place alpha blend of a BGRA sprite onto a BGR frame at (x, y), with clipping."""
    h, w = src_bgra.shape[:2]
    H, W = dst.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1 or opacity <= 0:
        return
    s = src_bgra[y0 - y:y1 - y, x0 - x:x1 - x]
    a = s[..., 3:4].astype(np.float32) * (opacity / 255.0)
    d = dst[y0:y1, x0:x1]
    d[:] = (s[..., :3].astype(np.float32) * a + d.astype(np.float32) * (1.0 - a)).astype(np.uint8)


def additive_blend(dst: np.ndarray, glow_bgr: np.ndarray, x: int, y: int) -> None:
    import cv2

    h, w = glow_bgr.shape[:2]
    H, W = dst.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1:
        return
    dst[y0:y1, x0:x1] = cv2.add(dst[y0:y1, x0:x1], glow_bgr[y0 - y:y1 - y, x0 - x:x1 - x])


def ease_in_out(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def ease_out(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 3


def slugify(text: str, max_len: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return (s or "episode")[:max_len]
