/* Anime Studio dashboard: uploads files from your computer to the GitHub repo, parses/validates scripts,
   and starts the GitHub Actions render (videos are delivered to Google Drive). No Google login, no build step. */
'use strict';

const LS = { settings: 'as_settings', cast: 'as_cast', script: 'as_script', meta: 'as_meta' };
const EXPRESSIONS = ['neutral', 'angry', 'shocked', 'happy', 'smirk'];
const ACTIONS = ['static', 'zoom_in', 'dramatic_zoom', 'pan_left', 'pan_right', 'camera_shake', 'speed_lines', 'aura_glow', 'flash', 'fight'];
const SHORT_TAGS = ['fight', 'dramatic_zoom', 'speed_lines', 'camera_shake'];
const PARTICLES = ['none', 'dust', 'embers', 'leaves', 'sakura', 'snow', 'rain'];
const NARRATOR = ['narrator', 'narration', 'voiceover', 'vo', 'none', ''];
const VOICES = [
  ['en-US-ChristopherNeural', 'Christopher - deep male (villain)'], ['en-US-AndrewNeural', 'Andrew - young male (hero)'],
  ['en-US-GuyNeural', 'Guy - energetic male'], ['en-US-BrianNeural', 'Brian - narrator male'], ['en-US-EricNeural', 'Eric - calm male'],
  ['en-US-AriaNeural', 'Aria - confident female'], ['en-US-JennyNeural', 'Jenny - warm female'], ['en-US-AnaNeural', 'Ana - child girl'],
  ['en-US-EmmaNeural', 'Emma - soft female'], ['en-GB-RyanNeural', 'Ryan - British male'], ['en-GB-SoniaNeural', 'Sonia - British female'],
  ['ja-JP-KeitaNeural', 'Keita - Japanese male'], ['ja-JP-NanamiNeural', 'Nanami - Japanese female'],
  ['hi-IN-MadhurNeural', 'Madhur - Hindi male'], ['hi-IN-SwaraNeural', 'Swara - Hindi female'],
];
const MAX_SECONDS = 60 * 60; // 60 min (long lessons with one presenter)

const SAMPLE = `Title: The Crimson Oath
Series: Blade of Dawn
Episode: 1

[Scene 1 | BG: Forest | Char: Narrator | Dialogue: "In a forest where the old gods still whisper, a young swordsman waits for his destiny." | Particles: leaves]
[Scene 1 | BG: Forest | Char: Hero | Expr: neutral | Voice: en-US-AndrewNeural | Pos: left | Dialogue: "Master always said this place was quiet. Too quiet, today."]
[Scene 1 | BG: Forest | Char: Hero | Expr: happy | Dialogue: "Still, it's a good day to train!"]

[Scene 2 | BG: Forest | Char: Villain | Expr: smirk | Voice: en-US-ChristopherNeural | Pitch: -8Hz | Pos: right | Aura: #b44cff | Dialogue: "So you are the last student of the Dawn School."]
[Scene 2 | BG: Forest | Char: Hero | Expr: shocked | Action: zoom_in | Dialogue: "Who are you? How do you know about my school?"]
[Scene 2 | BG: Forest | Char: Villain | Expr: smirk | Action: aura_glow | Dialogue: "I am the one who burned it to the ground."]

[Scene 3 | BG: Forest | Char: Hero | Expr: angry | Action: dramatic_zoom, speed_lines | Particles: embers | Dialogue: "You... I won't forgive you!"]
[Scene 3 | BG: Forest | Char: Villain | Expr: angry | Action: aura_glow | Dialogue: "Then show me your rage, child!"]
[Scene 3 | BG: Forest | Char: Hero | Expr: angry | Action: camera_shake, speed_lines, fight, flash | Dialogue: "Dawn Blade, first form!"]
[Scene 3 | BG: Forest | Char: Villain | Expr: shocked | Action: camera_shake, fight | Dialogue: "What? This power!"]

[Scene 4 | BG: Forest | Char: Villain | Expr: smirk | Action: zoom_in | Short: true | Dialogue: "Interesting. We will meet again, last student of Dawn."]
[Scene 4 | BG: Forest | Char: Hero | Expr: neutral | Action: pan_left | Dialogue: "Next time, I'll be ready."]
[Scene 4 | BG: Forest | Char: Narrator | Dialogue: "And so, the oath of crimson dawn began." | Pause: 1.5]`;

// ------------------------------------------------------------------ state & utils
const $ = (id) => document.getElementById(id);
const state = {
  settings: JSON.parse(localStorage.getItem(LS.settings) || '{}'),
  cast: JSON.parse(localStorage.getItem(LS.cast) || '{}'),
  assets: { characters: [], backgrounds: [], audio: [] },
  pollTimer: null,
};

function saveSettings() { localStorage.setItem(LS.settings, JSON.stringify(state.settings)); }
function saveCast() { localStorage.setItem(LS.cast, JSON.stringify(state.cast)); }
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
function stem(name) { return name.replace(/\.[^.]+$/, ''); }
function fmtTime(sec) { const m = Math.floor(sec / 60); const s = Math.round(sec % 60); return `${m}:${String(s).padStart(2, '0')}`; }
function fmtBytes(b) { b = Number(b || 0); return b > 1e9 ? (b / 1e9).toFixed(2) + ' GB' : b > 1e6 ? (b / 1e6).toFixed(1) + ' MB' : (b / 1e3).toFixed(0) + ' KB'; }
function isNarrator(n) { return NARRATOR.includes(String(n || '').trim().toLowerCase()); }

function toast(msg, kind = 'info') {
  const t = $('toast');
  t.textContent = msg;
  t.className = `fixed bottom-4 right-4 z-50 px-4 py-3 rounded-lg shadow-lg text-sm ${kind === 'error' ? 'bg-red-800' : kind === 'ok' ? 'bg-emerald-700' : 'bg-slate-700'}`;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add('hidden'), 4500);
}

function logRender(msg, kind = 'info') {
  const li = document.createElement('div');
  li.className = `msg-${kind}`;
  li.textContent = `[${new Date().toLocaleTimeString()}] ${msg}`;
  $('renderLog').appendChild(li);
}

// ------------------------------------------------------------------ tabs
document.querySelectorAll('.tab-btn').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('.tab-btn').forEach((x) => x.classList.remove('active'));
  b.classList.add('active');
  document.querySelectorAll('.tab-panel').forEach((p) => p.classList.add('hidden'));
  $(`tab-${b.dataset.tab}`).classList.remove('hidden');
  if (b.dataset.tab === 'cast') renderCast();
  if (b.dataset.tab === 'render') { refreshRuns(); $('driveLink').href = driveFolderUrl(); }
}));

// ------------------------------------------------------------------ settings (saved once, kept forever in this browser)
const DEFAULTS = {
  ghOwner: 'adarshmishracse', ghRepo: 'Anime', ghBranch: 'main', ghWorkflow: 'render_anime.yml',
  driveFolderId: '14K5Zjmb92lmLM8lhF9t1kziUKTsPrpUQ',
};
function setting(k) { return state.settings[k] || DEFAULTS[k] || ''; }
function openSettings() {
  $('setGhToken').value = state.settings.ghToken || '';
  $('setGhOwner').value = setting('ghOwner');
  $('setGhRepo').value = setting('ghRepo');
  $('setGhBranch').value = setting('ghBranch');
  $('setGhWorkflow').value = setting('ghWorkflow');
  $('setDriveFolder').value = setting('driveFolderId');
  $('settingsModal').classList.add('open');
}
function readSettingsForm() {
  Object.assign(state.settings, {
    ghToken: $('setGhToken').value.trim(), ghOwner: $('setGhOwner').value.trim(), ghRepo: $('setGhRepo').value.trim(),
    ghBranch: $('setGhBranch').value.trim(), ghWorkflow: $('setGhWorkflow').value.trim(),
    driveFolderId: extractDriveId($('setDriveFolder').value.trim()),
  });
  saveSettings();
}
function extractDriveId(v) { const m = v.match(/folders\/([A-Za-z0-9_-]+)/) || v.match(/id=([A-Za-z0-9_-]+)/); return m ? m[1] : v; }
$('btnSettings').onclick = openSettings;
$('btnCloseSettings').onclick = () => $('settingsModal').classList.remove('open');
$('btnSaveSettings').onclick = async () => {
  readSettingsForm();
  $('settingsModal').classList.remove('open');
  checkSetup();
  if (await checkConnection()) { toast('Saved. Connected to GitHub - you will not need to enter this again.', 'ok'); refreshAssets(); }
};
$('btnClearSettings').onclick = () => {
  if (!confirm('Remove token, settings, cast and script from this browser?')) return;
  Object.values(LS).forEach((k) => localStorage.removeItem(k));
  location.reload();
};
function checkSetup() { $('setupBanner').classList.toggle('hidden', !!state.settings.ghToken); }
function setStatus(ok, text) {
  const el = $('connStatus');
  el.textContent = text;
  el.className = `pill ${ok ? 'bg-emerald-900 text-emerald-300' : 'bg-slate-800 text-slate-400'}`;
}
async function checkConnection() {
  if (!state.settings.ghToken) { setStatus(false, 'Not connected - open Settings'); return false; }
  try {
    const repo = await gh('');
    if (repo.permissions && repo.permissions.push === false) {
      setStatus(false, 'Token is read-only');
      toast('Your GitHub token needs "Contents: Read and write" permission (edit the token on GitHub).', 'error');
      return false;
    }
    setStatus(true, 'Connected');
    return true;
  } catch (e) { setStatus(false, 'Not connected'); toast(e.message, 'error'); return false; }
}
function driveFolderUrl() { return `https://drive.google.com/drive/folders/${setting('driveFolderId')}`; }

// ------------------------------------------------------------------ GitHub API + repo storage (no Google login needed)
async function gh(path, opts = {}) {
  if (!state.settings.ghToken) throw new Error('Open Settings and paste your GitHub token (only once)');
  const res = await fetch(`https://api.github.com/repos/${setting('ghOwner')}/${setting('ghRepo')}${path}`, {
    ...opts,
    headers: { Authorization: `Bearer ${state.settings.ghToken}`, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', ...(opts.headers || {}) },
  });
  if (!res.ok) {
    const txt = await res.text();
    let msg = `GitHub ${res.status}: ${txt.slice(0, 200)}`;
    if (res.status === 401) msg = 'GitHub token is invalid or expired - create a new one and paste it in Settings';
    if (res.status === 403) msg = 'GitHub token is missing a permission (needs Contents: Read and write, Actions: Read and write)';
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return res.status === 204 ? null : res.json();
}
const repoPath = (p) => p.split('/').map(encodeURIComponent).join('/');

function utf8ToB64(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}
function fileToB64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(',')[1] || '');
    r.onerror = () => reject(new Error(`Could not read ${file.name}`));
    r.readAsDataURL(file);
  });
}
async function listRepoDir(dir) {
  try {
    const r = await gh(`/contents/${repoPath(dir)}?ref=${encodeURIComponent(setting('ghBranch'))}`);
    return Array.isArray(r) ? r.filter((f) => f.type === 'file' && f.name !== 'README.md') : [];
  } catch (e) { if (e.status === 404) return []; throw e; }
}
function putRepoFile(path, b64, message, sha, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('PUT', `https://api.github.com/repos/${setting('ghOwner')}/${setting('ghRepo')}/contents/${repoPath(path)}`);
    x.setRequestHeader('Authorization', `Bearer ${state.settings.ghToken}`);
    x.setRequestHeader('Accept', 'application/vnd.github+json');
    x.setRequestHeader('Content-Type', 'application/json');
    x.upload.onprogress = (e) => e.lengthComputable && onProgress && onProgress(e.loaded / e.total);
    x.onload = () => {
      if (x.status >= 200 && x.status < 300) return resolve(JSON.parse(x.responseText || '{}'));
      if (x.status === 403 || x.status === 404) return reject(new Error('Your GitHub token cannot save files. On GitHub edit the token: Repository access = Anime, Permissions -> Contents = Read and write. Then Update.'));
      if (x.status === 401) return reject(new Error('GitHub token is invalid or expired - create a new one and paste it in Settings'));
      reject(new Error(`Upload failed (${x.status}): ${x.responseText.slice(0, 200)}`));
    };
    x.onerror = () => reject(new Error('Network error during upload'));
    const body = { message, content: b64, branch: setting('ghBranch') };
    if (sha) body.sha = sha;
    x.send(JSON.stringify(body));
  });
}

// ------------------------------------------------------------------ assets tab (files from your computer -> repo assets/)
document.querySelectorAll('.dropzone').forEach((dz) => {
  const input = dz.querySelector('input');
  input.addEventListener('change', () => { handleUploads(dz.dataset.kind, [...input.files]); input.value = ''; });
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('drag'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
  dz.addEventListener('drop', (e) => { e.preventDefault(); dz.classList.remove('drag'); handleUploads(dz.dataset.kind, [...e.dataTransfer.files]); });
});

// ---- naming: the file name is how the video finds an image (Chintu.png -> Char: Chintu, Village.jpg -> BG: Village)
function looksUnnamed(fileStem) {
  return !/[A-Za-z\u0900-\u097F]{3,}/.test(fileStem) || /^(img|pxl|dsc|image|screenshot|photo|whatsapp|wa)[-_ ]?\d/i.test(fileStem);
}
function scriptNames(kind) {
  const txt = $('scriptText').value || '';
  const re = kind === 'backgrounds' ? /\b(?:BG|Background|Shot)\s*:\s*([^|\]\n]+)/gi : /\b(?:Char|Character)\s*:\s*([^|\]\n]+)/gi;
  const out = new Set(kind === 'characters' ? Object.keys(state.cast) : []);
  let m; while ((m = re.exec(txt))) { const n = m[1].trim(); if (n && !isNarrator(n)) out.add(n); }
  const have = new Set((state.assets[kind] || []).map((f) => stem(f.name).toLowerCase()));
  return [...out].filter((n) => !have.has(n.toLowerCase()));
}
function askName(kind, fileOrUrl, current) {
  return new Promise((resolve) => {
    const url = typeof fileOrUrl === 'string' ? fileOrUrl : URL.createObjectURL(fileOrUrl);
    $('namePreview').src = url;
    $('nameTitle').textContent = kind === 'backgrounds' ? 'Name this background' : kind === 'characters' ? 'Who is this character?' : 'Name this file';
    $('nameHint').textContent = kind === 'characters'
      ? 'Type the name exactly as in your script (Char: ...). A pose? Add it: Chintu_angry'
      : kind === 'backgrounds' ? 'Type the name used in your script (BG: ...)' : '';
    const names = scriptNames(kind);
    $('nameSuggest').innerHTML = names.map((n) => `<option value="${esc(n)}">`).join('');
    $('nameChips').innerHTML = names.slice(0, 12).map((n) => `<button type="button" class="pill bg-slate-700 hover:bg-pink-700" data-chip="${esc(n)}">${esc(n)}</button>`).join('');
    $('nameChips').querySelectorAll('[data-chip]').forEach((b) => b.onclick = () => { $('nameInput').value = b.dataset.chip; });
    $('nameInput').value = current || '';
    $('nameModal').classList.add('open');
    setTimeout(() => $('nameInput').focus(), 50);
    const done = (val) => {
      $('nameModal').classList.remove('open');
      if (typeof fileOrUrl !== 'string') URL.revokeObjectURL(url);
      resolve(val);
    };
    $('nameOk').onclick = () => done(($('nameInput').value || '').trim().replace(/[\\/:*?"<>|#%]+/g, '_') || null);
    $('nameSkip').onclick = () => done(null);
    $('nameInput').onkeydown = (e) => { if (e.key === 'Enter') $('nameOk').click(); };
  });
}

async function handleUploads(kind, files) {
  if (!files.length) return;
  if (!state.settings.ghToken) { openSettings(); return toast('Paste your GitHub token in Settings first (only once)', 'error'); }
  files.sort((a, b) => a.name.length - b.name.length); // Hero.png before Hero_fight.png so poses attach to Hero
  for (const file of files) {
    if (kind === 'characters' && !/\.(png|webp)$/i.test(file.name)) { toast(`${file.name}: characters must be PNG with transparency`, 'error'); continue; }
    if (file.size > 45 * 1024 * 1024) { toast(`${file.name} is over 45 MB - please compress it`, 'error'); continue; }
    let name = file.name.replace(/[\\/:*?"<>|#%]+/g, '_');
    if (kind !== 'audio' && looksUnnamed(stem(name))) {
      const chosen = await askName(kind, file, '');
      if (chosen) name = chosen + name.slice(name.lastIndexOf('.')).toLowerCase();
    }
    const row = document.createElement('div');
    row.className = 'card py-2';
    row.innerHTML = `<div class="flex text-sm mb-1"><span>${esc(name)}</span><span class="ml-auto text-slate-400">${fmtBytes(file.size)}</span></div><div class="progress"><div style="width:0%"></div></div>`;
    $('uploadQueue').appendChild(row);
    const bar = row.querySelector('.progress > div');
    try {
      const existing = (state.assets[kind] || []).find((f) => f.name === name);
      const b64 = await fileToB64(file);
      await putRepoFile(`assets/${kind}/${name}`, b64, `Upload ${kind}: ${name}`, existing && existing.sha,
        (p) => { bar.style.width = `${Math.round(p * 100)}%`; });
      bar.style.width = '100%';
      bar.style.background = '#10b981';
      if (kind === 'characters') {
        const cname = baseCharacterName(stem(name));
        if (!state.cast[cname]) { state.cast[cname] = defaultCast(cname); saveCast(); }
      }
      setTimeout(() => row.remove(), 2500);
    } catch (e) {
      bar.style.background = '#ef4444';
      row.insertAdjacentHTML('beforeend', `<div class="msg-error text-xs mt-1">${esc(e.message)}</div>`);
    }
    await refreshAssets(true);
  }
}

async function refreshAssets(quiet = false) {
  if (!state.settings.ghToken) return;
  try {
    for (const kind of ['characters', 'backgrounds', 'audio']) {
      const files = await listRepoDir(`assets/${kind}`);
      state.assets[kind] = files;
      $(`list-${kind}`).innerHTML = files.map((x) => `<li><span class="tag">${esc(stem(x.name))}</span><a href="${esc(x.html_url)}" target="_blank" rel="noopener" class="truncate">${esc(x.name)}</a><span class="ml-auto text-slate-500">${fmtBytes(x.size)}</span><button data-ren="${esc(x.path)}" data-kind="${kind}" data-sha="${x.sha}" data-url="${esc(x.download_url || '')}" class="text-slate-300 hover:text-white" title="Rename">✏️</button><button data-del="${esc(x.path)}" data-sha="${x.sha}" class="text-red-400 hover:text-red-300" title="Delete">✕</button></li>`).join('') || '<li class="text-slate-500">No files yet</li>';
    }
    document.querySelectorAll('[data-ren]').forEach((b) => b.onclick = () => renameAsset(b.dataset.ren, b.dataset.kind, b.dataset.sha, b.dataset.url));
    document.querySelectorAll('[data-del]').forEach((b) => b.onclick = async () => {
      if (!confirm('Delete this file?')) return;
      try {
        await gh(`/contents/${repoPath(b.dataset.del)}`, {
          method: 'DELETE', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: `Delete ${b.dataset.del}`, sha: b.dataset.sha, branch: setting('ghBranch') }),
        });
      } catch (e) { toast(e.message, 'error'); }
      refreshAssets();
    });
    fillSongSelects();
  } catch (e) { if (!quiet) toast(e.message, 'error'); }
}
$('btnRefreshAssets').onclick = () => refreshAssets();

async function renameAsset(path, kind, sha, url) {
  const oldName = path.split('/').pop();
  const ext = oldName.slice(oldName.lastIndexOf('.')).toLowerCase();
  const chosen = await askName(kind, kind === 'audio' ? '' : url, stem(oldName));
  if (!chosen || chosen + ext === oldName) return;
  const newPath = `assets/${kind}/${chosen}${ext}`;
  try {
    toast(`Renaming to ${chosen}${ext} ...`);
    const blob = await gh(`/git/blobs/${sha}`); // works for big files, unlike the contents API
    const existing = (state.assets[kind] || []).find((f) => f.name === `${chosen}${ext}`);
    await putRepoFile(newPath, blob.content.replace(/\n/g, ''), `Rename ${oldName} -> ${chosen}${ext}`, existing && existing.sha);
    await gh(`/contents/${repoPath(path)}`, {
      method: 'DELETE', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: `Rename ${oldName} -> ${chosen}${ext}`, sha, branch: setting('ghBranch') }),
    });
    if (kind === 'characters') { const c = baseCharacterName(chosen); if (!state.cast[c]) { state.cast[c] = defaultCast(c); saveCast(); } }
    toast(`Renamed to ${chosen}${ext}`, 'ok');
  } catch (e) { toast(e.message, 'error'); }
  refreshAssets();
}

function fillSongSelects() {
  const audio = state.assets.audio.map((a) => a.name);
  const meta = loadMeta();
  const opt = (sel, list, first) => { sel.innerHTML = (first ? `<option value="">${first}</option>` : '') + list.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join(''); };
  opt($('metaOp'), audio, 'No OP song');
  opt($('metaEd'), audio, 'No ED song');
  opt($('metaBgm'), audio.filter((n) => !/^(op|ed)[_ -]/i.test(n)), '');
  $('metaOp').value = meta.op || audio.find((n) => /^op[_ -]/i.test(n)) || '';
  $('metaEd').value = meta.ed || audio.find((n) => /^ed[_ -]/i.test(n)) || '';
  [...$('metaBgm').options].forEach((o) => { o.selected = (meta.bgm || []).includes(o.value); });
}

// ------------------------------------------------------------------ cast tab
function defaultCast(name) {
  const idx = Object.keys(state.cast).length;
  const voice = /villain|demon|king|lord|boss/i.test(name) ? 'en-US-ChristopherNeural'
    : /girl|princess|she|lady|queen/i.test(name) ? 'en-US-AriaNeural'
      : ['en-US-AndrewNeural', 'en-US-GuyNeural', 'en-US-AriaNeural', 'en-US-EricNeural', 'en-US-AnaNeural'][idx % 5];
  return { voice, pitch: '+0Hz', rate: '+0%', position: 'auto', flip: false, aura_color: '#ffb347' };
}
function renderCast() {
  const names = Object.keys(state.cast);
  const images = new Set(state.assets.characters.map((c) => stem(c.name).toLowerCase()));
  $('castBody').innerHTML = names.map((n) => {
    const c = state.cast[n];
    const voiceOpts = VOICES.map(([v, l]) => `<option value="${v}" ${c.voice === v ? 'selected' : ''}>${esc(l)}</option>`).join('')
      + (VOICES.some(([v]) => v === c.voice) ? '' : `<option value="${esc(c.voice)}" selected>${esc(c.voice)}</option>`);
    return `<tr data-name="${esc(n)}">
      <td class="font-bold">${esc(n)}</td>
      <td><select data-k="voice" class="input">${voiceOpts}</select></td>
      <td><input data-k="pitch" class="input w-24" value="${esc(c.pitch)}"/></td>
      <td><input data-k="rate" class="input w-24" value="${esc(c.rate)}"/></td>
      <td><select data-k="position" class="input">${['auto', 'left', 'center', 'right', 'far_left', 'far_right'].map((p) => `<option ${c.position === p ? 'selected' : ''}>${p}</option>`).join('')}</select></td>
      <td><input data-k="flip" type="checkbox" ${c.flip ? 'checked' : ''}/></td>
      <td><input data-k="aura_color" type="color" value="${esc(c.aura_color || '#ffb347')}"/></td>
      <td>${images.has(n.toLowerCase()) ? '<span class="msg-ok">✓ uploaded</span>' : '<span class="msg-warn">placeholder</span>'}</td>
      <td><button data-remove class="text-red-400">✕</button></td></tr>`;
  }).join('') || '<tr><td colspan="9" class="text-slate-500 p-3">No characters yet. Upload PNGs or click Sync.</td></tr>';
  $('castBody').querySelectorAll('tr[data-name]').forEach((tr) => {
    const n = tr.dataset.name;
    tr.querySelectorAll('[data-k]').forEach((el) => el.addEventListener('change', () => {
      state.cast[n][el.dataset.k] = el.type === 'checkbox' ? el.checked : el.value.trim();
      saveCast();
    }));
    tr.querySelector('[data-remove]').onclick = () => { delete state.cast[n]; saveCast(); renderCast(); };
  });
}
// "Hero_fight" is a pose of "Hero" when Hero.png exists or Hero is already in the cast
function baseCharacterName(fileStem) {
  const known = new Set([...state.assets.characters.map((c) => stem(c.name).toLowerCase()), ...Object.keys(state.cast).map((n) => n.toLowerCase())]);
  const m = fileStem.match(/^(.+?)[_\- ]([^_\- ]+)$/);
  if (m && known.has(m[1].toLowerCase())) {
    return Object.keys(state.cast).find((n) => n.toLowerCase() === m[1].toLowerCase()) || m[1];
  }
  return fileStem;
}
$('btnSyncCast').onclick = () => {
  state.assets.characters.forEach((c) => { const n = baseCharacterName(stem(c.name)); if (!state.cast[n]) state.cast[n] = defaultCast(n); });
  try {
    const ep = parseScriptInput($('scriptText').value);
    Object.entries(ep.characters || {}).forEach(([n, cfg]) => {
      if (!state.cast[n]) state.cast[n] = defaultCast(n);
      ['voice', 'pitch', 'rate', 'position', 'aura_color'].forEach((k) => { if (cfg[k]) state.cast[n][k] = cfg[k]; });
    });
  } catch (e) { /* script may be empty */ }
  saveCast(); renderCast(); toast('Cast synced', 'ok');
};
$('btnAddCast').onclick = () => {
  const n = $('newCastName').value.trim();
  if (!n) return;
  if (!state.cast[n]) state.cast[n] = defaultCast(n);
  $('newCastName').value = '';
  saveCast(); renderCast();
};

// ------------------------------------------------------------------ script parsing (mirrors backend/episode_schema.py)
const FIELD_ALIASES = {
  bg: 'bg', background: 'bg', char: 'char', character: 'char', speaker: 'char', expr: 'expr', expression: 'expr', emotion: 'expr',
  action: 'action', actions: 'action', camera: 'action', vfx: 'action', voice: 'voice', dialogue: 'dialogue', line: 'dialogue', text: 'dialogue',
  pause: 'pause', particles: 'particles', fx: 'particles', short: 'short', short_worthy: 'short', pos: 'pos', position: 'pos',
  pitch: 'pitch', rate: 'rate', aura: 'aura', transition: 'transition', flip: 'flip',
  pose: 'pose', shot: 'shot', cg: 'shot', cutin: 'shot', cut_in: 'shot', move: 'move', moves: 'move', motion: 'move',
};
const MOVES = ['enter_left', 'enter_right', 'exit_left', 'exit_right', 'walk_left', 'walk_right', 'jump', 'dash', 'attack', 'hit',
  'dodge', 'float', 'power_up', 'turn', 'tilt', 'tilt_left', 'tilt_right', 'shake_head', 'lean_in', 'bounce', 'recoil', 'nod'];
function splitFields(body) {
  const parts = []; let cur = ''; let quote = null;
  for (const ch of body) {
    if ('"“”'.includes(ch) && (quote === null || '"”'.includes(ch))) { quote = quote ? null : ch; cur += ch; }
    else if (ch === '|' && quote === null) { parts.push(cur.trim()); cur = ''; }
    else cur += ch;
  }
  if (cur.trim()) parts.push(cur.trim());
  return parts.filter(Boolean);
}
const unquote = (v) => { v = v.trim(); if (v.length >= 2 && '"“\''.includes(v[0]) && '"”\''.includes(v[v.length - 1])) v = v.slice(1, -1); return v.trim(); };
const tags = (v) => String(v || '').split(/[,+/;]/).map((t) => t.trim().toLowerCase().replace(/[ -]/g, '_')).filter(Boolean);
const truthy = (v) => ['1', 'true', 'yes', 'y', 'on'].includes(String(v).trim().toLowerCase());

// Accepts every common script layout (ChatGPT output varies):
//  1. [Scene 1 | BG: Room | Char: Hero | Dialogue: "Hi"]
//  2. [Scene 1 | BG: Room | Char: Hero | Expr: happy]   followed by the spoken text on the next line(s)
//  3. Hero: Hi there!   /   Hero (smiling): Hi there!
//  4. blocks:  Scene 1 / BG: Room / Character: Hero / Expression: happy / Dialogue: Hi   (dialogue may be on the next line)
// Visual notes (Action/Move descriptions, "On screen:" ...) are kept as notes and never read aloud.
function parseScriptText(text) {
  const ep = { scenes: [], characters: {} };
  const scenes = {}; const order = [];
  let sceneKey = '1'; let block = null; let last = null; const skipped = [];
  const known = new Set(Object.keys(state.cast || {}).map((n) => n.toLowerCase()));
  const NOTE_KEYS = /^(on[_ ]?screen|screen|board|whiteboard|visual|visuals|note|notes|direction|stage|stage[_ ]direction|scene[_ ]description|description|setting|location|shot[_ ]description|sfx|sound|music|duration|time|camera[_ ]angle)$/i;
  const DIALOGUE_KEYS = /^(dialogue|dialog|line|text|speech|says|say|script|narration|voice[_ ]?over|vo|explanation|teacher|lecture)$/i;
  const getScene = () => {
    if (!scenes[sceneKey]) { scenes[sceneKey] = { id: sceneKey, lines: [], actions: [] }; order.push(sceneKey); }
    return scenes[sceneKey];
  };
  const isVoiceId = (v) => /^[a-z]{2,3}-[A-Z]{2}-[A-Za-z]+Neural$/.test(String(v || '').trim());
  const cleanText = (t) => unquote(String(t || '').replace(/^\*+|\*+$/g, '').replace(/^\s*[-–—]\s*/, '').trim());
  const pushLine = (e) => {
    const sc = getScene();
    if (e.bg) sc.bg = unquote(e.bg);
    if (e.particles) sc.particles = e.particles.toLowerCase();
    if (e.short) sc.short_worthy = truthy(e.short);
    if (e.transition) sc.transition = e.transition.toLowerCase();
    const dialogue = cleanText(e.dialogue || '');
    const char = unquote(e.char || (e._narr ? 'Narrator' : (last && !dialogue ? last.char : 'Narrator')));
    const ln = { char, expr: (e.expr || '').toLowerCase() || null, dialogue, actions: tags(e.action) };
    if (e.voice && isVoiceId(e.voice)) ln.voice = e.voice.trim();
    ['pitch', 'rate'].forEach((k) => { if (e[k]) ln[k] = e[k].trim(); });
    if (e.pose) ln.pose = unquote(e.pose).toLowerCase().replace(/ /g, '_');
    if (e.shot) ln.shot = unquote(e.shot);
    if (e.move) ln.moves = tags(e.move);
    if (e.pause) { const pz = parseFloat(e.pause); if (!isNaN(pz)) ln.pause = pz; }
    sc.lines.push(ln);
    if (!isNarrator(char)) {
      known.add(char.toLowerCase());
      const ch = ep.characters[char] = ep.characters[char] || {};
      if (e.voice && isVoiceId(e.voice) && !ch.voice) ch.voice = e.voice.trim();
      ['pitch', 'rate'].forEach((k) => { if (e[k] && !ch[k]) ch[k] = e[k].trim(); });
      if (e.pos) ch.position = e.pos.toLowerCase();
      if (e.aura) ch.aura_color = e.aura.trim();
      if (e.flip) ch.flip = truthy(e.flip);
    }
    last = ln;
    return ln;
  };
  // a block/bracket without dialogue waits for the spoken text on the next line(s)
  const flush = () => {
    if (!block) return;
    const b = block; block = null;
    if (b.dialogue) pushLine(b);
    else { const sc = getScene(); if (b.bg) sc.bg = unquote(b.bg); if (b.char && !isNarrator(b.char)) last = { char: unquote(b.char), _pending: b }; }
  };
  const speak = (txt) => {
    txt = cleanText(txt);
    if (!txt) return;
    if (block) { block.dialogue = txt; flush(); return; }
    if (last && last._pending) { const b = last._pending; b.dialogue = txt; pushLine(b); return; }
    if (last) { pushLine({ char: last.char, expr: last.expr || '', voice: last.voice, dialogue: txt }); return; }
    pushLine({ dialogue: txt, _narr: true });
  };

  for (const raw of text.split(/\r?\n/)) {
    let line = raw.trim();
    if (!line || line.startsWith('//') || /^[-=_*]{3,}$/.test(line)) continue;
    line = line.replace(/^#+\s*/, '').replace(/^\*\*(.+?):?\*\*:?/, (m0, g) => (/:/.test(m0) ? `${g}:` : g)).replace(/^\*\*|\*\*$/g, '').trim();
    if (!line) continue;
    const m = line.match(/^\[(.*)\]$/);
    if (m) {
      flush();
      const e = {};
      for (const f of splitFields(m[1])) {
        const sm = f.match(/^scene\s*[:#-]?\s*([\w.-]+)/i);
        if (sm) { sceneKey = sm[1].replace(/^0+(?=\d)/, ''); continue; }
        const i = f.indexOf(':');
        if (i < 0) continue;
        const rawKey = f.slice(0, i).trim().toLowerCase().replace(/ /g, '_');
        const key = DIALOGUE_KEYS.test(rawKey) ? 'dialogue' : FIELD_ALIASES[rawKey];
        if (rawKey === 'narration' || rawKey === 'voice_over' || rawKey === 'voiceover') e._narr = true;
        if (key) e[key] = f.slice(i + 1).trim();
      }
      if (e.dialogue) pushLine(e);
      else if (e.char) block = e;                       // spoken text follows on the next line(s)
      else { const sc = getScene(); if (e.bg) sc.bg = unquote(e.bg); } // pure visual note: never spoken
      continue;
    }
    const h = line.match(/^(title|series|episode|op|ed|bgm)\s*:\s*(.+)$/i);
    if (h && !block) {
      const k = h[1].toLowerCase(); const v = h[2].trim();
      if (k === 'episode') ep.episode_number = parseInt(v.replace(/\D/g, ''), 10) || 1;
      else if (k === 'op') ep.op_song = v; else if (k === 'ed') ep.ed_song = v;
      else if (k === 'bgm') ep.bgm = v.split(',').map((x) => x.trim()).filter(Boolean);
      else ep[k] = v;
      continue;
    }
    const sh = line.match(/^scene\s*[:#-]?\s*([\w.-]+)\s*[:.\-–—]?\s*(.*)$/i);
    if (sh && /^\d|^[ivx]+$/i.test(sh[1])) {
      flush(); last = null;
      sceneKey = sh[1].replace(/^0+(?=\d)/, '');
      const sc0 = getScene();
      if (sh[2] && !sc0.bg && !/^[|[]/.test(sh[2])) sc0.bg = cleanText(sh[2]).replace(/[:.]+$/, '');
      continue;
    }
    const kv = line.match(/^([A-Za-z\u0900-\u097F][\w\u0900-\u097F .'-]{0,30}?)\s*(\(([^)]*)\))?\s*:\s*(.*)$/);
    if (kv) {
      const rawKey = kv[1].trim().toLowerCase().replace(/ /g, '_');
      const val = kv[4].trim();
      if (NOTE_KEYS.test(rawKey)) { if (/^(setting|location|scene_description)$/i.test(rawKey) && !getScene().bg) getScene().bg = val; continue; }
      if (DIALOGUE_KEYS.test(rawKey)) {
        const narr = /^(narration|voice_?over|vo)$/i.test(rawKey);
        if (!block) block = narr ? { _narr: true } : (last && last._pending ? last._pending : (last ? { char: last.char, voice: last.voice } : {}));
        if (val) { block.dialogue = val; flush(); }
        continue;
      }
      const key = FIELD_ALIASES[rawKey];
      if (key) {
        if (key === 'char' && block && block.char) flush();
        if (!block) block = {};
        block[key] = val;
        continue;
      }
      // "TSH: Hello students" or "TSH (smiling): ..." -> a spoken line by that speaker
      const name = kv[1].trim();
      if (val && (known.has(name.toLowerCase()) || isNarrator(name) || name.split(/\s+/).length <= 3)) {
        flush();
        const e = { char: isNarrator(name) ? 'Narrator' : name, dialogue: val };
        if (kv[3]) e.expr = kv[3];
        pushLine(e);
        continue;
      }
    }
    if (line.length > 1) speak(line); else skipped.push(line);
  }
  flush();
  ep.scenes = order.map((k) => scenes[k]).filter((sc) => sc.lines.length);
  ep._skipped = skipped;
  return ep;
}

function parseScriptInput(text) {
  const t = text.trim();
  if (!t) throw new Error('Script is empty');
  if (t.startsWith('{')) {
    const j = JSON.parse(t);
    if (!Array.isArray(j.scenes)) throw new Error('JSON script needs a "scenes" array');
    j.characters = j.characters || {};
    j.scenes.forEach((s) => (s.lines || []).forEach((l) => { if (!isNarrator(l.char) && !j.characters[l.char]) j.characters[l.char] = {}; }));
    return j;
  }
  return parseScriptText(t);
}

function lineSeconds(text, rate = '+0%') {
  if (!text) return 0;
  const r = 1 + (parseFloat(String(rate).replace(/[^0-9.\-]/g, '')) || 0) / 100;
  const cjk = (text.match(/[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]/g) || []).length;
  const words = (text.match(/[A-Za-z0-9\u0900-\u097F']+/g) || []).length;
  return (words / 2.6 + cjk / 7) / Math.max(r, 0.3) + 0.3;
}

function validate(ep) {
  const errors = []; const warnings = []; const info = [];
  if (!ep.scenes.length) errors.push('No scenes found. Each line must look like [Scene 1 | BG: ... | Char: ... | Dialogue: "..."]');
  const spoken = ep.scenes.reduce((n, sc) => n + (sc.lines || []).filter((l) => (l.dialogue || '').trim()).length, 0);
  if (ep.scenes.length && !spoken) errors.push('No spoken text found in the script - the video would be silent. Put the words after "Dialogue:" or on the line below the [ ... ] line.');
  if ((ep._skipped || []).length) warnings.push(`${ep._skipped.length} line(s) were not understood and skipped: ${ep._skipped.slice(0, 3).join(' / ')}`);
  const bgNames = new Set(state.assets.backgrounds.map((b) => stem(b.name).toLowerCase()));
  const charImgs = new Set(state.assets.characters.map((b) => stem(b.name).toLowerCase()));
  const allImgs = new Set([...bgNames, ...charImgs]);
  const haveAssets = state.assets.backgrounds.length + state.assets.characters.length > 0;
  let total = 0; let lines = 0; const durations = [];
  ep.scenes.forEach((sc, i) => {
    const label = `Scene ${sc.id ?? i + 1}`;
    if (!sc.lines || !sc.lines.length) { warnings.push(`${label}: no lines (skipped)`); return; }
    if (!sc.bg) warnings.push(`${label}: no BG set (procedural background)`);
    else if (haveAssets && !bgNames.has(sc.bg.toLowerCase())) warnings.push(`${label}: background "${sc.bg}" not uploaded (procedural background will be used)`);
    if (sc.particles && !PARTICLES.includes(sc.particles)) warnings.push(`${label}: unknown particles "${sc.particles}"`);
    const cast = new Set(sc.lines.filter((l) => !isNarrator(l.char)).map((l) => l.char));
    if (cast.size > 3) warnings.push(`${label}: ${cast.size} characters - only the first 3 appear on screen`);
    let d = 1.2;
    sc.lines.forEach((l, j) => {
      lines++;
      if (l.expr && !EXPRESSIONS.includes(l.expr)) warnings.push(`${label} line ${j + 1}: unknown expression "${l.expr}" (neutral used)`);
      (l.actions || []).forEach((a) => { if (!ACTIONS.includes(a)) warnings.push(`${label} line ${j + 1}: unknown action "${a}" ignored`); });
      (l.moves || []).forEach((m) => { if (!MOVES.includes(m)) warnings.push(`${label} line ${j + 1}: unknown move "${m}" ignored`); });
      if ((l.moves || []).some((m) => ['attack', 'dash'].includes(m)) && cast.size < 2) info.push(`${label} line ${j + 1}: "${l.moves.join(', ')}" works best with an opponent on screen`);
      if (!l.dialogue && !(l.actions || []).length && !l.shot) warnings.push(`${label} line ${j + 1}: empty dialogue`);
      if (haveAssets && l.pose && !isNarrator(l.char) && !['_', '-', ' '].some((s) => charImgs.has(`${l.char}${s}${l.pose}`.toLowerCase()))) {
        warnings.push(`${label} line ${j + 1}: pose image "${l.char}_${l.pose}.png" not uploaded (base image used)`);
      }
      if (haveAssets && l.shot && !allImgs.has(stem(l.shot).toLowerCase())) {
        warnings.push(`${label} line ${j + 1}: action shot "${l.shot}" not uploaded (normal scene shown)`);
      }
      const cfg = state.cast[l.char] || (ep.characters || {})[l.char] || {};
      d += lineSeconds(l.dialogue, l.rate || cfg.rate) + (l.pause ?? (l.dialogue ? 0.45 : 1.5));
    });
    durations.push({ d, score: scoreScene(sc) });
    total += d;
  });
  Object.keys(ep.characters || {}).forEach((n) => {
    if (haveAssets && !charImgs.has(n.toLowerCase())) warnings.push(`Character "${n}" has no PNG uploaded (placeholder will be drawn)`);
    if (!state.cast[n] && !(ep.characters[n] || {}).voice) info.push(`Character "${n}" has no voice - a default will be assigned (set it in Cast)`);
  });
  if (total > MAX_SECONDS) errors.push(`Estimated runtime ${fmtTime(total)} exceeds the 60:00 cap. Split into two episodes.`);
  if (total < 45) info.push('Episodes shorter than 45 s produce a single Short of the whole episode.');
  return { errors, warnings, info, total, lines, shorts: estimateShorts(durations, total) };
}
function scoreScene(sc) {
  const all = new Set([...(sc.actions || []), ...sc.lines.flatMap((l) => l.actions || [])]);
  return SHORT_TAGS.filter((t) => all.has(t)).length + (sc.short_worthy ? 3 : 0);
}
function estimateShorts(durations, total) {
  const setting = $('metaShorts').value;
  if (setting !== 'auto') return Math.min(Number(setting), total >= 15 ? 3 : 0);
  if (total < 15) return 0;
  if (total <= 55) return 1;
  const target = total >= 600 ? 3 : 2;
  return Math.min(target, Math.max(1, Math.floor(total / 50)));
}

function loadMeta() { return JSON.parse(localStorage.getItem(LS.meta) || '{}'); }
function saveMeta() {
  localStorage.setItem(LS.meta, JSON.stringify({
    series: $('metaSeries').value, episode: $('metaEpisode').value, title: $('metaTitle').value, op: $('metaOp').value, ed: $('metaEd').value,
    bgm: [...$('metaBgm').selectedOptions].map((o) => o.value), bgmVol: $('metaBgmVol').value, particles: $('metaParticles').value, shorts: $('metaShorts').value,
  }));
}

function buildEpisode() {
  const ep = parseScriptInput($('scriptText').value);
  const characters = {};
  const names = new Set([...Object.keys(ep.characters || {})]);
  ep.scenes.forEach((s) => (s.lines || []).forEach((l) => { if (!isNarrator(l.char)) names.add(l.char); }));
  names.forEach((n) => { characters[n] = { ...((ep.characters || {})[n] || {}), ...(state.cast[n] || {}) }; });
  return {
    title: $('metaTitle').value.trim() || ep.title || 'Untitled Episode',
    series: $('metaSeries').value.trim() || ep.series || 'My Anime Series',
    episode_number: parseInt($('metaEpisode').value, 10) || ep.episode_number || 1,
    op_song: $('metaOp').value || ep.op_song || null,
    ed_song: $('metaEd').value || ep.ed_song || null,
    bgm: [...$('metaBgm').selectedOptions].map((o) => o.value).concat(ep.bgm || []),
    bgm_volume_db: Number($('metaBgmVol').value),
    settings: { letterbox: true, subtitles: true, shorts_count: $('metaShorts').value, default_particles: $('metaParticles').value },
    characters,
    scenes: ep.scenes,
    created_at: new Date().toISOString(),
  };
}

function runValidation(showToast = true) {
  const out = $('validationOut');
  try {
    const ep = buildEpisode();
    const v = validate(ep);
    $('statRuntime').textContent = fmtTime(v.total);
    $('statShorts').textContent = v.shorts;
    $('statScenes').textContent = ep.scenes.length;
    $('statLines').textContent = v.lines;
    $('runtimeBar').style.width = `${Math.min(100, (v.total / MAX_SECONDS) * 100)}%`;
    $('runtimeBar').style.background = v.total > MAX_SECONDS ? '#ef4444' : '#db2777';
    const items = [
      ...v.errors.map((m) => `<div class="msg-error">✖ ${esc(m)}</div>`),
      ...v.warnings.map((m) => `<div class="msg-warn">⚠ ${esc(m)}</div>`),
      ...v.info.map((m) => `<div class="msg-info">ℹ ${esc(m)}</div>`),
    ];
    if (!v.errors.length) items.unshift('<div class="msg-ok">✔ Script is valid and ready to render</div>');
    out.innerHTML = items.join('');
    if (showToast) toast(v.errors.length ? 'Script has errors' : 'Script valid', v.errors.length ? 'error' : 'ok');
    return { ep, v };
  } catch (e) {
    out.innerHTML = `<div class="msg-error">✖ ${esc(e.message)}</div>`;
    if (showToast) toast(e.message, 'error');
    return null;
  }
}

$('btnValidate').onclick = () => runValidation(true);
$('btnSample').onclick = () => {
  if ($('scriptText').value.trim() && !confirm('Replace the current script with the sample?')) return;
  $('scriptText').value = SAMPLE;
  localStorage.setItem(LS.script, SAMPLE);
  runValidation(false);
};
$('btnImportFile').onclick = () => $('scriptFile').click();
$('scriptFile').onchange = async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  $('scriptText').value = await f.text();
  localStorage.setItem(LS.script, $('scriptText').value);
  runValidation(true);
  e.target.value = '';
};
let validateTimer;
$('scriptText').addEventListener('input', () => {
  localStorage.setItem(LS.script, $('scriptText').value);
  clearTimeout(validateTimer);
  validateTimer = setTimeout(() => runValidation(false), 700);
});
['metaSeries', 'metaEpisode', 'metaTitle', 'metaOp', 'metaEd', 'metaBgm', 'metaParticles', 'metaShorts'].forEach((id) => $(id).addEventListener('change', () => { saveMeta(); runValidation(false); }));
$('metaBgmVol').addEventListener('input', () => { $('metaBgmVolLabel').textContent = `${$('metaBgmVol').value} dB`; saveMeta(); });
$('btnShowJson').onclick = () => {
  try { $('jsonOut').textContent = JSON.stringify(buildEpisode(), null, 2); $('jsonModal').classList.add('open'); } catch (e) { toast(e.message, 'error'); }
};
$('btnCloseJson').onclick = () => $('jsonModal').classList.remove('open');
$('btnCopyJson').onclick = async () => { await navigator.clipboard.writeText($('jsonOut').textContent); toast('Copied', 'ok'); };
$('btnDownloadJson').onclick = () => {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([$('jsonOut').textContent], { type: 'application/json' }));
  a.download = 'episode.json';
  a.click();
};

// ------------------------------------------------------------------ Generate: save script to repo episodes/ -> render starts by itself
$('btnGenerate').onclick = async () => {
  const btn = $('btnGenerate');
  const r = runValidation(false);
  if (!r) return toast('Fix the script first (Script tab)', 'error');
  if (r.v.errors.length) return toast(r.v.errors[0], 'error');
  if (!state.settings.ghToken) { openSettings(); return toast('Paste your GitHub token in Settings first (only once)', 'error'); }
  btn.disabled = true;
  $('renderLog').innerHTML = '';
  try {
    logRender(`Episode: "${r.ep.title}" - ${r.ep.scenes.length} scenes, est. ${fmtTime(r.v.total)}, ${r.v.shorts} Shorts`);
    const slug = r.ep.title.replace(/[^A-Za-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 40) || 'episode';
    const name = `EP${String(r.ep.episode_number).padStart(2, '0')}_${slug}_${Date.now()}.json`;
    const since = Date.now() - 15000;
    logRender('Saving the episode script ...');
    await putRepoFile(`episodes/${name}`, utf8ToB64(JSON.stringify(r.ep, null, 1)), `Render ${r.ep.title}`);
    logRender(`Saved episodes/${name}. Rendering starts automatically ...`, 'ok');
    trackRun(since);
  } catch (e) {
    logRender(e.message, 'error');
    toast(e.message, 'error');
  } finally {
    btn.disabled = false;
  }
};

function badge(run) {
  const st = run.status === 'completed' ? run.conclusion : run.status;
  const cls = { success: 'bg-emerald-700', failure: 'bg-red-700', cancelled: 'bg-slate-600', in_progress: 'bg-amber-600', queued: 'bg-slate-700' }[st] || 'bg-slate-700';
  return { st, cls };
}
async function failureReason(runId) {
  try {
    const jobs = await gh(`/actions/runs/${runId}/jobs`);
    const out = [];
    for (const j of jobs.jobs || []) {
      const ann = await gh(`/check-runs/${j.id}/annotations`);
      ann.filter((a) => a.annotation_level === 'failure' && !/^Process completed with exit code/.test(a.message))
        .forEach((a) => out.push(a.message));
      if (!out.length) {
        const bad = (j.steps || []).find((sp) => sp.conclusion === 'failure');
        if (bad) out.push(`Step failed: ${bad.name}`);
      }
    }
    return out.join('\n') || 'Unknown - open the run on GitHub to see the log';
  } catch (e) { return e.message; }
}
async function showFailure(runId) {
  const why = await failureReason(runId);
  logRender(`Reason: ${why}`, 'error');
  $('runTracker').classList.remove('hidden');
  toast(why.slice(0, 300), 'error');
}
const workflowRuns = (q) => gh(`/actions/workflows/${encodeURIComponent(setting('ghWorkflow'))}/runs?${q}`);

function trackRun(sinceMs, knownId = null) {
  clearInterval(state.pollTimer);
  $('runTracker').classList.remove('hidden');
  let runId = knownId; let tries = 0;
  const poll = async () => {
    try {
      if (!runId) {
        const r = await workflowRuns('per_page=10');
        const run = (r.workflow_runs || []).find((x) => new Date(x.created_at).getTime() >= sinceMs);
        if (!run) { if (++tries > 20) { clearInterval(state.pollTimer); logRender('Run did not appear - check the Actions tab on GitHub', 'warn'); } return; }
        runId = run.id;
        logRender(`Run #${run.run_number} started`, 'ok');
      }
      const run = await gh(`/actions/runs/${runId}`);
      const { st, cls } = badge(run);
      $('runBadge').textContent = st;
      $('runBadge').className = `pill ${cls}`;
      $('runLink').href = run.html_url;
      $('runElapsed').textContent = `elapsed ${fmtTime((Date.now() - new Date(run.run_started_at || run.created_at).getTime()) / 1000)}`;
      const jobs = await gh(`/actions/runs/${runId}/jobs`);
      const steps = (jobs.jobs || []).flatMap((j) => j.steps || []);
      $('runSteps').innerHTML = steps.map((sp) => {
        const icon = sp.status === 'completed' ? (sp.conclusion === 'success' ? '✅' : sp.conclusion === 'skipped' ? '⏭️' : '❌') : sp.status === 'in_progress' ? '⏳' : '▫️';
        return `<li>${icon} ${esc(sp.name)}</li>`;
      }).join('');
      if (run.status === 'completed') {
        clearInterval(state.pollTimer);
        logRender(`Run finished: ${run.conclusion}`, run.conclusion === 'success' ? 'ok' : 'error');
        if (run.conclusion === 'failure') showFailure(runId);
        if (run.conclusion === 'success') toast('Episode + Shorts are ready in Google Drive (Completed_Episodes / Completed_Shorts)', 'ok');
        refreshRuns();
      }
    } catch (e) { logRender(e.message, 'error'); }
  };
  poll();
  state.pollTimer = setInterval(poll, 15000);
}

async function refreshRuns() {
  if (!state.settings.ghToken) return;
  try {
    const r = await workflowRuns('per_page=8');
    $('recentRuns').innerHTML = (r.workflow_runs || []).map((run) => {
      const { st, cls } = badge(run);
      return `<li class="flex items-center gap-2"><span class="pill ${cls}">${esc(st)}</span><a class="text-pink-400 underline truncate" target="_blank" rel="noopener" href="${esc(run.html_url)}">#${run.run_number} ${esc(run.display_title || '')}</a><span class="text-slate-500 text-xs ml-auto whitespace-nowrap">${new Date(run.created_at).toLocaleString()}</span>${run.status !== 'completed' ? `<button data-track="${run.id}" class="text-xs text-amber-400">track</button>` : ''}${run.conclusion === 'failure' ? `<button data-why="${run.id}" class="text-xs text-red-400 underline">why?</button>` : ''}</li>`;
    }).join('') || '<li class="text-slate-500">No runs yet</li>';
    document.querySelectorAll('[data-track]').forEach((b) => b.onclick = () => trackRun(0, Number(b.dataset.track)));
    document.querySelectorAll('[data-why]').forEach((b) => b.onclick = () => showFailure(Number(b.dataset.why)));
  } catch (e) { $('recentRuns').innerHTML = `<li class="msg-error">${esc(e.message)}</li>`; }
}
$('btnRefreshRuns').onclick = refreshRuns;

// ------------------------------------------------------------------ init
(function init() {
  checkSetup();
  $('driveLink').href = driveFolderUrl();
  $('scriptText').value = localStorage.getItem(LS.script) || '';
  const m = loadMeta();
  $('metaSeries').value = m.series || '';
  $('metaEpisode').value = m.episode || '';
  $('metaTitle').value = m.title || '';
  $('metaBgmVol').value = m.bgmVol || -22;
  $('metaBgmVolLabel').textContent = `${$('metaBgmVol').value} dB`;
  $('metaParticles').value = m.particles || 'dust';
  $('metaShorts').value = m.shorts || 'auto';
  if ($('scriptText').value) runValidation(false);
  checkConnection().then((ok) => { if (ok) refreshAssets(true); });
})();
