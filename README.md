# Anime Studio: ₹0 Cloud 2D Anime Episode + Auto-Shorts Generator

Write a script in the browser and click **Generate**. GitHub Actions then renders a 1080p/24fps anime episode
(up to 60 min: ~20 min anime episodes or 40–50 min single-presenter lessons) plus 2–3 vertical YouTube Shorts, and delivers them to your Google Drive.
It needs no GPU and no paid servers, and nothing renders on your laptop.

```
GitHub Pages (frontend/) ──GitHub token──► repo: assets/<kind>/ (images, music)  +  episodes/<EP>.json
                                                                   │ push to episodes/ starts the render
                                                                   ▼
                              GitHub Actions (backend/*.py + FFmpeg) ──► Google Drive /Completed_Episodes/ + /Completed_Shorts/
```

| File | Role |
|---|---|
| `frontend/index.html`, `app.js`, `style.css` | Studio dashboard: asset uploader, cast/voices, script editor with validator and runtime estimate, one-click render and live run tracker |
| `backend/face_animator.py` | One PNG per character → face detection, lip-sync mouths, blinks, angry/shocked/happy/smirk expressions, breathing, aura mask |
| `backend/audio_engine.py` | edge-tts voices per character, timeline, RMS lip-sync, BGM pitch/tempo variation or a procedural score, −12 dB auto-ducking, OP/ED merge |
| `backend/video_renderer.py` | Parallax compositing, zoom/shake/pan, speed lines, aura glow, particles, letterbox, subtitles, per-scene FFmpeg chunks |
| `backend/shorts_generator.py` | Picks the climax windows → 1080×1920 with a blurred background, speaker-tracking crop, hook banner and word-by-word captions |
| `backend/drive_manager.py` | Drive auth, folder layout, downloads, resumable uploads, queue cleanup, quota checks |
| `backend/main.py` | Orchestrator (Drive queue mode and local test mode) |
| `backend/episode_schema.py`, `common.py` | Script parser/validator and shared FFmpeg/text helpers |
| `backend/get_refresh_token.py` | One-time helper that creates the Drive refresh token |
| `.github/workflows/render_anime.yml` | The render job (starts on every new file in `episodes/`; also `workflow_dispatch`) |
| `.github/workflows/pages.yml` | Publishes `frontend/` to GitHub Pages (anime.anxra.in) |

---

## 15-minute setup

### 1. Create the GitHub repository (2 min)
1. Create a new repository, for example `anime-studio`. **Public** repos get free unlimited Actions minutes on 4-core runners. Private repos get 2,000 free minutes/month on 2-core runners.
2. Push this folder to it:
   ```bash
   git init && git add . && git commit -m "Anime studio"
   git branch -M main
   git remote add origin https://github.com/<you>/anime-studio.git
   git push -u origin main
   ```

### 2. Google Cloud: enable the Drive API and create an OAuth client (5 min)
1. Open <https://console.cloud.google.com/>, create a project (e.g. "anime-studio"), then go to **APIs & Services → Library → Google Drive API → Enable**.
2. Go to **APIs & Services → OAuth consent screen** and choose **External**. Fill in the app name and your email, and add yourself as a test user.
   Then click **Publish app** (set it to "In production"). In *Testing* mode, Google expires refresh tokens after 7 days and your renders would stop working.
   Google will say the app is unverified. That is fine for personal use: on the sign-in screen click *Advanced → Go to app*.
3. Go to **APIs & Services → Credentials → Create credentials → OAuth client ID → Web application**:
   - **Authorized redirect URIs:** `http://127.0.0.1:8765/`
   - Copy the **Client ID** and **Client secret**.

### 3. Create the Drive folder and the refresh token (3 min)
1. In Google Drive, create a folder such as `AnimeStudio`. Open it and copy the ID from the URL (`drive.google.com/drive/folders/<THIS_PART>`).
2. On your computer, run (standard library only, nothing to install):
   ```bash
   python backend/get_refresh_token.py --client-id <CLIENT_ID> --client-secret <CLIENT_SECRET>
   ```
   Sign in, allow access, and copy the printed JSON line: `{"client_id": ..., "client_secret": ..., "refresh_token": ...}`.

> Service accounts have **no Drive storage quota**, so uploads to a personal "My Drive" fail. Use the OAuth refresh token above.
> `GDRIVE_SERVICE_ACCOUNT_JSON` only works if the root folder is on a Google Workspace **Shared Drive**.

### 4. Add the GitHub secrets (2 min)
In the repo, go to **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Value |
|---|---|
| `GDRIVE_OAUTH_JSON` | The JSON line from step 3 |
| `GDRIVE_ROOT_FOLDER_ID` | The Drive folder ID |

Optional: under the **Variables** tab, add `AUTO_PRUNE_OLD` = `true` to delete the oldest renders automatically when Drive is full.

### 5. Host the dashboard on GitHub Pages with your domain (5 min, free for public repos)
1. Repo **Settings → Pages → Build and deployment → Source: GitHub Actions**.
2. **Actions → Deploy Studio Dashboard → Run workflow** (`pages.yml` also redeploys on every push to `frontend/`).
3. **Settings → Pages → Custom domain**: `anime.anxra.in` → **Save**.
4. At your DNS provider (Cloudflare for anxra.in), add a **CNAME** record: name `anime`, target `<you>.github.io`, proxy **DNS only (grey cloud)**.
5. When GitHub shows the domain as verified (10–30 min), tick **Enforce HTTPS**.

### 6. Create a GitHub token for the dashboard (1 min)
Go to **GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token**:
- Repository access: **Only select repositories → anime-studio**
- Permissions: **Contents: Read and write** and **Actions: Read and write** (Metadata: Read is added automatically)

### 7. Configure the dashboard (1 min)
Open https://anime.anxra.in, click **Settings**, paste the token and click **Save**. Owner, repo, branch and workflow are pre-filled.
That is the only input ever needed: the browser remembers it permanently, and there is no Google login in the browser
(the render job reaches Drive through the GitHub secrets from step 4).

The token lives only in your browser's `localStorage`. Use **Clear all stored data** on shared computers.
Uploaded images and music are stored in the repo's `assets/` folder. **In a public repo, anyone can see them.**

---

## Making an episode

1. **Assets tab:** upload from your computer once; files stay in the repo for every future episode. One transparent PNG per character. The filename becomes the character name (`Hero.png` → `Hero`). Upload background images (`Forest.jpg` → `BG: Forest`) and royalty-free audio. Name your theme songs `OP_Song.mp3`/`.mp4` and `ED_Song.mp3`/`.mp4`; anything else counts as BGM.
2. **Cast tab:** click **Sync**, then pick a voice, pitch (`-8Hz` for deeper), rate (`+10%` for faster), screen position, flip and aura colour for each character.
3. **Script tab:** paste a script, or click **Load sample**. The validator shows errors, the estimated runtime (60-min cap) and the expected number of Shorts as you type.
4. **Render tab:** click **Generate Full Episode + Shorts**. The script is saved to `episodes/` and the render starts by itself; the tracker shows each step live. You can close the page.
   Rendering takes roughly 4–5× the video length (a 20-minute episode ≈ 1.5 h, a 50-minute lesson ≈ 4 h). GitHub stops any job after 6 hours, so keep one video under about 60 minutes. Results appear in Drive:
   - `/Completed_Episodes/EP01_Title.mp4` plus `EP01_Title_thumbnail.jpg`
   - `/Completed_Shorts/EP01_Title_Short1.mp4` … plus a `.txt` with a suggested title, description and hashtags
   - `/Logs/` holds the full render log of every run. A failed input is renamed `FAILED_…` instead of being retried forever.

### Script format
```
Title: The Crimson Oath
Series: Blade of Dawn
Episode: 1

[Scene 1 | BG: Forest | Char: Narrator | Dialogue: "In a forest where the old gods whisper..." | Particles: leaves]
[Scene 1 | BG: Forest | Char: Hero | Expr: neutral | Voice: en-US-AndrewNeural | Pos: left | Dialogue: "Too quiet today."]
[Scene 2 | BG: Forest | Char: Villain | Expr: smirk | Voice: en-US-ChristopherNeural | Pitch: -8Hz | Aura: #b44cff | Dialogue: "So you are the last student."]
[Scene 3 | BG: Forest | Char: Hero | Expr: angry | Action: dramatic_zoom, speed_lines | Dialogue: "I won't forgive you!"]
[Scene 3 | BG: Forest | Char: Hero | Expr: angry | Action: camera_shake, fight, flash | Dialogue: "Dawn Blade, first form!"]
```
| Field | Values |
|---|---|
| `Expr` | `neutral` (blinks every 3.5 s), `angry` (tilted brows, red eye shadow, 💢 vein), `shocked` (wide eyes, blue stress lines, tremor), `happy` (blush, smile), `smirk` (one-sided smile, raised brow) |
| `Action` | `zoom_in`, `dramatic_zoom`, `camera_shake`, `speed_lines`, `aura_glow`, `pan_left`, `pan_right`, `flash`, `fight` |
| `Particles` | `dust`, `embers`, `leaves`, `sakura`, `snow`, `rain`, `none` |
| Others | `Voice`, `Pitch`, `Rate`, `Pos` (`left/center/right/far_left/far_right`), `Aura` (`#hex`), `Short: true`, `Pause: 1.5`, `Transition: fade` |

| `Pose` | Switches the character to another image: `Pose: fight` → `Hero_fight.png`. It stays until another pose is set, and `Pose: default` goes back to `Hero.png` |
| `Move` | Body acting: `enter_left/right`, `exit_left/right`, `walk_left/right`, `jump`, `dash`, `attack` (lunges at the nearest opponent with afterimages, an impact burst and an inverted impact frame; the target is knocked back automatically), `hit`, `dodge`, `float`, `power_up`, `turn`, `tilt`, `tilt_left/right`, `shake_head`, `lean_in`, `bounce`, `recoil`, `nod`. Several can be combined: `Move: power_up, tilt` |
| `Shot` | Shows a full-screen action illustration during that line: `Shot: Hero_slash` → `Hero_slash.jpg` (upload it to Backgrounds) |

Characters are never frozen: their heads tilt and sway (a mesh warp on the neck), their bodies sway and breathe, and each line starts with an automatic gesture based on the expression (angry → leans in, shocked → recoils, happy → bounces, smirk → tilts the head). An explicit `Move:` replaces that automatic gesture.

Use `Char: Narrator` for off-screen narration. Scenes tagged `fight` / `dramatic_zoom` / `speed_lines` / `camera_shake` or `Short: true` are picked for Shorts.
A JSON script (`{"title": ..., "characters": {...}, "scenes": [{"bg": ..., "lines": [...]}]}`) works too. Use **View JSON** in the dashboard to see the exact schema.

### Getting a professional anime look (AI art workflow)
This tool animates your images. It does not draw them, so the final quality depends mostly on your art.
1. **Design each character once.** Make a character sheet in your AI image tool and save the exact prompt and seed (or a reference image). Reuse them for every image so the face, hair and outfit stay identical.
2. **Make 4–6 poses per main character**, all front-facing or three-quarter, from the waist up, the same size, on a plain background. For example: `Hero.png` (calm), `Hero_fight.png` (sword raised), `Hero_sad.png`, `Hero_shout.png`, `Hero_hurt.png`.
   Keep the mouth **closed** and the eyes **open** in every pose: the tool animates the mouth and blinks itself.
3. **Remove the background** with a free tool and export a transparent PNG. Use at least 1000 px height.
4. **Backgrounds** should be 16:9, at least 1920×1080, with no characters in them. Use the same art style and lighting as the characters.
5. **Action shots** carry the fights: 3–6 dramatic 16:9 illustrations per episode (a sword clash, a punch landing, a power-up, a close-up of eyes). Use them with `Shot:` plus `Action: camera_shake, speed_lines, flash`.
6. **Check every new pose** with `python backend/face_animator.py Hero_fight.png --out face_debug` and add a `Hero_fight.face.json` if the boxes are off.
7. **Pacing matters as much as art.** Switch the shot or pose every 3–6 seconds, keep scenes 10–30 s long, and put a `Shot:` or `dramatic_zoom` at every emotional peak.

**Fixing face detection:** anime faces are detected with MediaPipe, then the anime LBP cascade, then a silhouette heuristic. To check a character locally, run
`python backend/face_animator.py Hero.png --out face_debug` and look at the boxes and the expression sheet. If they are off, add
`"face": {"left_eye": [x, y, w, h], "right_eye": [...], "mouth": [...]}` (fractions 0–1 of the image size) to that character in the JSON.
Alternatively, upload a sidecar file `Hero.face.json` (same keys) next to `Hero.png`. This works per pose too, for example `Hero_fight.face.json`.

---

## Local test (optional, no Drive)
```bash
pip install -r backend/requirements.txt          # plus FFmpeg on PATH (or: pip install imageio-ffmpeg)
python backend/main.py --local --episode examples/episode_01.txt --assets assets --out output --workers 2
```
Put PNGs and audio in `assets/` (missing ones become procedural placeholders). If edge-tts can't reach the server, `--allow-tts-fallback` uses placeholder babble.
To test the dashboard locally, run `cd frontend && python -m http.server 8000`.

## How it stays at ₹0 and inside the runner limits
- **Memory:** each scene streams raw frames straight into an FFmpeg pipe and is written as its own `.mp4` chunk. Then RAM is freed (`gc.collect()`), and the chunks are joined losslessly with `ffmpeg -f concat -safe 0 -c copy`. Peak RAM stays around 1–2 GB, well under 7 GB.
- **Time:** scenes render in parallel processes (one fewer than the core count), and expression/mouth sprites are cached. The job has a 350-minute timeout, and queue mode stops taking new episodes after 60% of its time budget.
- **Size:** x264 `veryfast`, CRF 21, capped at 3.5 Mbps → a 20-minute episode comes to about 250–350 MB. The runner's temp files are deleted after each episode. Scripts stay in `episodes/` as a history (re-render one via **Actions → Render Anime Episode → Run workflow → episode_path**).
- **Copyright:** voices come from Microsoft Edge neural TTS. Music is your own royalty-free tracks with a unique pitch/tempo variation, or a score generated from scratch.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `OAuth refresh failed` | The consent screen is still in *Testing*: publish it, then re-run `get_refresh_token.py` |
| `Service accounts have no Drive storage` | Use `GDRIVE_OAUTH_JSON` instead of a service account |
| Dashboard `GitHub 404` | Wrong owner/repo, or the token was not given access to this repo |
| Dashboard `GitHub 403` | The token is missing **Actions: Read and write** |
| Google popup `origin_mismatch` | Add `https://anime.anxra.in` to *Authorized JavaScript origins* |
| Mouth or eyes drawn in the wrong place | Run the `face_animator.py` debug, then add a `face` override |
| Render ran out of time | Split the episode, or keep `--workers` at the default on public repos (4 cores) |
