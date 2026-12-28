"""Full pipeline orchestrator.

Cloud (GitHub Actions):
    python backend/main.py                       # process the Drive Episode_Input queue
    python backend/main.py --episode-id <ID>     # process one specific Drive file
Local test (no Drive):
    python backend/main.py --local --episode examples/episode_01.txt --assets assets --out output
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import setup_logging, slugify, concat_copy, media_duration  # noqa: E402
from episode_schema import is_narrator, load_episode_file, normalize_episode  # noqa: E402
import audio_engine as ae  # noqa: E402
import video_renderer as vr  # noqa: E402
import shorts_generator as sg  # noqa: E402

log = logging.getLogger("anime.main")


def needed_asset_names(episode: Dict[str, Any]) -> set:
    names = set()
    for sc in episode["scenes"]:
        names.add(sc["bg"].lower())
        for ln in sc["lines"]:
            if ln.get("shot"):
                names.add(ln["shot"].lower())
                names.add(Path(ln["shot"]).stem.lower())
            if ln.get("pose"):
                image = str(episode["characters"].get(ln["char"], {}).get("image") or ln["char"])
                for base in {ln["char"], Path(image).stem}:
                    for sep in ("_", "-", " "):
                        names.add(f"{base}{sep}{ln['pose']}".lower())
    for name, cfg in episode["characters"].items():
        names.add(name.lower())
        names.add(str(cfg.get("image") or name).lower())
        names.add(Path(str(cfg.get("image") or name)).stem.lower())
    for k in ("op_song", "ed_song"):
        if episode.get(k):
            names.add(episode[k].lower())
            names.add(Path(episode[k]).stem.lower())
    for b in episode.get("bgm", []):
        names.add(b.lower())
        names.add(Path(b).stem.lower())
    return names


def auto_assign_assets(episode: Dict[str, Any], assets) -> None:
    """Phone uploads often have names like 1000190386.png. When a character/background has no image with
    its name, use the uploaded images that match no name, in a fixed order (same result in every process)."""
    names = [n.lower() for n in episode["characters"]]

    def claimed(p: Path) -> bool:
        st = p.stem.lower()
        return any(st == n or st.startswith((n + "_", n + "-", n + " ")) for n in names)

    free_chars = sorted({p for p in assets.kind_files["characters"] if not claimed(p)}, key=lambda p: p.name.lower())
    for name, cfg in episode["characters"].items():
        if assets.find_image(cfg.get("image") or name) or assets.find_image(name):
            continue
        if not free_chars:
            break
        p = free_chars.pop(0)
        cfg["image"] = p.stem
        log.warning("No image named '%s': using uploaded %s (rename it to %s.png to choose yourself)", name, p.name, name)

    # free-text backgrounds ("Classroom with a large whiteboard") -> an uploaded image named by a keyword in it
    def words(t: str) -> set:
        return {w for w in re.split(r"[^a-z0-9\u0900-\u097f]+", t.lower()) if len(w) > 2}

    for sc in episode["scenes"]:
        if assets.find_image(sc["bg"]):
            continue
        sw = words(sc["bg"])
        hits = [p for p in sorted(assets.kind_files["backgrounds"], key=lambda p: p.name.lower())
                if words(p.stem) and words(p.stem) <= sw]
        if hits:
            log.info("Background '%s' -> %s", sc["bg"], hits[0].name)
            sc["bg"] = hits[0].stem

    bg_names = []
    for sc in episode["scenes"]:
        if sc["bg"] not in bg_names and not assets.find_image(sc["bg"]):
            bg_names.append(sc["bg"])
    bg_stems = {sc["bg"].lower() for sc in episode["scenes"]}
    free_bgs = sorted({p for p in assets.kind_files["backgrounds"] if p.stem.lower() not in bg_stems},
                      key=lambda p: p.name.lower())
    if bg_names and free_bgs:
        mapping = {b: free_bgs[i % len(free_bgs)].stem for i, b in enumerate(bg_names)}
        for sc in episode["scenes"]:
            if sc["bg"] in mapping:
                sc["bg"] = mapping[sc["bg"]]
        log.warning("Backgrounds without a matching image now use uploaded images: %s", mapping)


def render_episode(episode_path: Path, assets_dir: Path, out_dir: Path, work_dir: Path, workers: int,
                   skip_shorts: bool = False, allow_tts_fallback: bool = False, resume: bool = False) -> Dict[str, Any]:
    t0 = time.time()
    raw = load_episode_file(episode_path)
    episode, warnings = normalize_episode(raw)
    for w in warnings:
        log.warning("Script: %s", w)
    log.info("Episode '%s' (EP %d): %d scenes, %d characters", episode["title"], episode["episode_number"],
             len(episode["scenes"]), len(episode["characters"]))
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    assets = vr.AssetLibrary(assets_dir, work_dir / "generated")
    auto_assign_assets(episode, assets)
    seed = int(hashlib.sha1(f"{episode['series']}|{episode['episode_number']}".encode()).hexdigest()[:8], 16)

    # 1. voices + timeline
    # TTS_CACHE_DIR is kept between CI runs, so a retried render does not regenerate finished lines
    synth = ae.VoiceSynth(os.environ.get("TTS_CACHE_DIR") or (work_dir / "tts"), allow_fallback=allow_tts_fallback)
    try:
        timeline = ae.build_timeline(episode, synth)
    except ae.EdgeUnavailable as exc:
        # the free online voice service is refusing requests: redo every line with the offline Piper voices,
        # so the whole episode keeps consistent voices and nothing depends on the network any more
        log.warning("%s -> switching this episode to offline Piper voices", exc)
        synth.engine = "piper"
        timeline = ae.build_timeline(episode, synth)
    (work_dir / "timeline.json").write_text(json.dumps(timeline, indent=1))
    log.info("Timeline: %.1f s (%.1f min) in %d scenes", timeline["duration"], timeline["duration"] / 60, len(timeline["scenes"]))

    # 2. audio mix (dialogue + ducked BGM)
    bgm_paths = [p for p in (assets.find_audio(b) for b in episode["bgm"]) if p]
    if episode["bgm"] and not bgm_paths:
        log.warning("None of the BGM files %s were found; using procedural score", episode["bgm"])
    main_wav = ae.mix_episode_audio(timeline, bgm_paths, episode["bgm_volume_db"], seed, work_dir / "main_audio.wav")

    # 3. video chunks -> lossless concat -> mux
    cfg = vr.RenderConfig(letterbox=episode["settings"]["letterbox"], subtitles=episode["settings"]["subtitles"])
    chunks = vr.render_episode_chunks(episode, timeline, assets_dir, work_dir / "generated", cfg, workers, resume)
    video_only = work_dir / "main_video.mp4"
    concat_copy(chunks, video_only, work_dir)
    main_mp4 = ae.mux_main(video_only, main_wav, work_dir / "main.mp4")
    if not resume:
        for c in chunks:
            c.unlink(missing_ok=True)

    # 4. OP / ED
    parts: List[Path] = []
    title_png = work_dir / "title_card.png"
    vr.make_title_card(episode, title_png)
    for kind, key in (("op", "op_song"), ("ed", "ed_song")):
        song = assets.find_audio(episode.get(key))
        if episode.get(key) and not song:
            log.warning("%s song '%s' not found in assets; skipping", kind.upper(), episode.get(key))
        if not song:
            continue
        seg = work_dir / f"{kind}.mp4"
        dur = ae.theme_duration(song, episode["theme_max_seconds"])
        try:
            if ae.has_video_stream(song):
                ae.merge_theme_song(song, seg, episode["theme_max_seconds"], overlay_png=title_png if kind == "op" else None)
            else:
                vis = vr.render_theme_visual(kind, dur, episode, assets, work_dir / f"{kind}_visual.mp4", cfg)
                ae.merge_theme_song(song, seg, episode["theme_max_seconds"], visual_mp4=vis)
            parts.append((kind, seg))
        except Exception as exc:  # noqa: BLE001
            log.error("Could not build %s segment (%s); continuing without it", kind.upper(), exc)
    ordered = [p for k, p in parts if k == "op"] + [main_mp4] + [p for k, p in parts if k == "ed"]
    base = f"EP{episode['episode_number']:02d}_{slugify(episode['title'], 50)}"
    final = out_dir / f"{base}.mp4"
    if len(ordered) == 1:
        shutil.copyfile(main_mp4, final)
    else:
        concat_copy(ordered, final, work_dir)
    log.info("Episode ready: %s (%.1f MB, %.1f min)", final, final.stat().st_size / 1e6, media_duration(final) / 60)

    # 5. thumbnail + shorts
    outputs: Dict[str, Any] = {"episode": final, "shorts": [], "extras": []}
    try:
        thumb = vr.make_thumbnail(episode, timeline, assets, out_dir / f"{base}_thumbnail.jpg")
        outputs["extras"].append(thumb)
    except Exception as exc:  # noqa: BLE001
        log.warning("Thumbnail failed: %s", exc)
    if not skip_shorts:
        outputs["shorts"] = sg.generate_shorts(episode, timeline, assets, main_wav, out_dir / "shorts")
    log.info("Pipeline finished in %.1f min", (time.time() - t0) / 60)
    return outputs


def run_local(args) -> int:
    work = Path(args.work or tempfile.mkdtemp(prefix="anime_work_"))
    out = render_episode(Path(args.episode), Path(args.assets), Path(args.out), work, args.workers,
                         args.skip_shorts, args.allow_tts_fallback, resume=args.keep_work)
    print(json.dumps({k: [str(x) for x in v] if isinstance(v, list) else str(v) for k, v in out.items()}, indent=2))
    if not args.keep_work:
        shutil.rmtree(work, ignore_errors=True)
    return 0


REPO_ROOT = Path(__file__).resolve().parent.parent
EPISODE_EXT = (".json", ".txt")


def github_error(title: str, message: str) -> None:
    """Publish the failure reason as a GitHub annotation so the dashboard can show it (logs need a login)."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    def enc(s: str) -> str:
        return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::error title={enc(title).replace(',', ' ').replace(':', ' ')}::{enc(message[:900])}", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### ❌ {title}\n\n```\n{message[:3000]}\n```\n")


def repo_episode_items(list_file: str) -> List[Dict[str, Any]]:
    """Episode files committed to the repo (episodes/*.json|txt) listed by the workflow."""
    items = []
    for line in Path(list_file).read_text(encoding="utf-8").splitlines():
        rel = line.strip()
        p = (REPO_ROOT / rel).resolve()
        if rel and p.suffix.lower() in EPISODE_EXT and p.is_file() and REPO_ROOT in p.parents:
            items.append({"name": p.name, "repo_path": p})
    return items


def run_drive(args) -> int:
    from drive_manager import DriveManager

    drive = DriveManager.from_env()
    folders = drive.ensure_structure()
    if args.episode_list and Path(args.episode_list).exists():
        items = repo_episode_items(args.episode_list)  # scripts pushed from the dashboard to the repo
    elif args.episode_id:
        items = [drive.get_meta(args.episode_id)]
    else:
        items = drive.queued_episodes()
    if not items:
        log.info("No episode to render; nothing to do")
        return 0
    started = time.time()
    budget = args.max_minutes * 60
    failures = 0
    tts_failures = 0
    for item in items:
        if time.time() - started > budget * 0.6 and item is not items[0]:
            log.warning("Time budget nearly used; leaving %s for the next run", item["name"])
            continue
        root = Path(tempfile.mkdtemp(prefix="anime_job_"))
        log_path = root / "render.log"
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logging.getLogger().addHandler(handler)
        try:
            log.info("=== Processing %s ===", item["name"])
            if "repo_path" in item:
                ep_file = Path(shutil.copy(item["repo_path"], root / item["name"]))
            else:
                ep_file = drive.download(item["id"], root / item["name"])
            episode, _ = normalize_episode(load_episode_file(ep_file))
            # assets: images/audio uploaded from the dashboard live in the repo's assets/ folder;
            # anything placed in Drive /Assets is used too (repo copy wins on name clashes)
            assets_root = root / "assets"
            repo_assets = REPO_ROOT / "assets"
            if repo_assets.exists():
                shutil.copytree(repo_assets, assets_root / "0_repo")
            try:
                drive.download_assets(assets_root / "1_drive", needed_asset_names(episode))
            except Exception as exc:  # noqa: BLE001
                log.warning("Drive assets skipped: %s", exc)
            drive.ensure_free_space(1500 * 1024 * 1024, os.environ.get("AUTO_PRUNE_OLD", "false").lower() == "true")
            outputs = render_episode(ep_file, assets_root, root / "out", root / "work", args.workers, args.skip_shorts)
            drive.upload(outputs["episode"], folders["episodes"])
            for extra in outputs["extras"]:
                drive.upload(extra, folders["episodes"])
            for s in outputs["shorts"]:
                drive.upload(s, folders["shorts"])
            if "id" in item:
                drive.delete(item["id"])  # auto-clean the Drive input queue
            log.info("Done: %s delivered to Google Drive", item["name"])
        except Exception as exc:  # noqa: BLE001
            failures += 1
            if "edge-tts failed" in str(exc):
                tts_failures += 1
            log.error("FAILED %s: %s\n%s", item["name"], exc, traceback.format_exc())
            github_error(f"Render failed: {item['name']}", f"{type(exc).__name__}: {exc}")
            if "id" in item:
                try:
                    drive.rename(item["id"], f"FAILED_{item['name']}")
                except Exception:  # noqa: BLE001
                    pass
        finally:
            logging.getLogger().removeHandler(handler)
            handler.close()
            try:
                drive.upload(log_path, folders["logs"], name=f"{Path(item['name']).stem}_{int(time.time())}.log")
                drive.cleanup_logs()
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not upload log: %s", exc)
            shutil.rmtree(root, ignore_errors=True)  # free runner disk
    if failures and failures == tts_failures:
        return 75  # only the voice service failed: the workflow waits and retries (finished lines are cached)
    return 1 if failures else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Anime Series & Auto-Shorts generator")
    ap.add_argument("--local", action="store_true", help="Run without Google Drive")
    ap.add_argument("--episode", help="Local episode file (.json or bracket-format .txt)")
    ap.add_argument("--assets", default="assets", help="Local assets folder")
    ap.add_argument("--out", default="output", help="Local output folder")
    ap.add_argument("--work", help="Work folder (default: temp)")
    ap.add_argument("--keep-work", action="store_true", help="Keep the work folder and reuse rendered chunks")
    ap.add_argument("--episode-id", default=os.environ.get("EPISODE_FILE_ID", ""), help="Drive file id to process")
    ap.add_argument("--episode-list", default=os.environ.get("EPISODE_LIST", ""), help="File listing repo episode paths to render")
    ap.add_argument("--workers", type=int, default=int(os.environ.get("RENDER_WORKERS", max(1, min(3, (os.cpu_count() or 2) - 1)))))
    ap.add_argument("--max-minutes", type=float, default=float(os.environ.get("MAX_MINUTES", 330)))
    ap.add_argument("--skip-shorts", action="store_true")
    ap.add_argument("--allow-tts-fallback", action="store_true", help="Use synthetic babble if edge-tts is unreachable")
    ap.add_argument("--log-level", default="INFO")
    args = ap.parse_args()
    setup_logging(args.log_level)
    if args.local:
        if not args.episode:
            ap.error("--local requires --episode")
        return run_local(args)
    return run_drive(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        github_error("Render job crashed", f"{type(exc).__name__}: {exc}")
        raise
