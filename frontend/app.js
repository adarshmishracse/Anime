/* Anime Studio dashboard: Drive uploads (Google Identity Services), script parsing/validation,
   episode JSON builder and GitHub Actions trigger + live status tracker. No build step needed. */
'use strict';

const LS = { settings: 'as_settings', cast: 'as_cast', script: 'as_script', meta: 'as_meta' };
const DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive';
const FOLDER_MIME = 'application/vnd.google-apps.folder';
const STRUCTURE = {
  assets: 'Assets', characters: 'Assets/Characters', backgrounds: 'Assets/Backgrounds', audio: 'Assets/Audio',
  input: 'Episode_Input', episodes: 'Completed_Episodes', shorts: 'Completed_Shorts', logs: 'Logs',
};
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
const MAX_SECONDS = 20 * 60;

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
  token: null, tokenExpiry: 0, tokenClient: null, pollTimer: null,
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
  if (b.dataset.tab === 'render') { refreshRuns(); if (state.token) refreshOutputs(); }
}));

// ------------------------------------------------------------------ settings modal
function openSettings() {
  const s = state.settings;
  $('setGhToken').value = s.ghToken || '';
  $('setGhOwner').value = s.ghOwner || '';
  $('setGhRepo').value = s.ghRepo || '';
  $('setGhBranch').value = s.ghBranch || 'main';
  $('setGhWorkflow').value = s.ghWorkflow || 'render_anime.yml';
  $('setClientId').value = s.clientId || '';
  $('setRootId').value = s.rootId || '';
  $('folderIds').textContent = s.folders ? JSON.stringify(s.folders, null, 2) : 'Not initialised yet';
  $('settingsModal').classList.add('open');
}
function readSettingsForm() {
  const prevRoot = state.settings.rootId;
  Object.assign(state.settings, {
    ghToken: $('setGhToken').value.trim(), ghOwner: $('setGhOwner').value.trim(), ghRepo: $('setGhRepo').value.trim(),
    ghBranch: $('setGhBranch').value.trim() || 'main', ghWorkflow: $('setGhWorkflow').value.trim() || 'render_anime.yml',
    clientId: $('setClientId').value.trim(), rootId: extractDriveId($('setRootId').value.trim()),
  });
  if (prevRoot !== state.settings.rootId) delete state.settings.folders;
  saveSettings();
}
function extractDriveId(v) { const m = v.match(/folders\/([A-Za-z0-9_-]+)/) || v.match(/id=([A-Za-z0-9_-]+)/); return m ? m[1] : v; }
$('btnSettings').onclick = openSettings;
$('btnCloseSettings').onclick = () => $('settingsModal').classList.remove('open');
$('btnSaveSettings').onclick = () => { readSettingsForm(); $('settingsModal').classList.remove('open'); toast('Settings saved', 'ok'); checkSetup(); };
$('btnClearSettings').onclick = () => {
  if (!confirm('Remove token, settings, cast and script from this browser?')) return;
  Object.values(LS).forEach((k) => localStorage.removeItem(k));
  sessionStorage.clear();
  location.reload();
};
$('btnInitFolders').onclick = async () => {
  readSettingsForm();
  try {
    const f = await ensureFolders(true);
    $('folderIds').textContent = JSON.stringify(f, null, 2);
    toast('Drive folders ready', 'ok');
  } catch (e) { toast(e.message, 'error'); }
};
function checkSetup() {
  const s = state.settings;
  $('setupBanner').classList.toggle('hidden', !!(s.ghToken && s.ghOwner && s.ghRepo && s.clientId && s.rootId));
}

// ------------------------------------------------------------------ Google Drive
function getToken(interactive = true) {
  return new Promise((resolve, reject) => {
    if (state.token && Date.now() < state.tokenExpiry - 60000) return resolve(state.token);
    const cached = JSON.parse(sessionStorage.getItem('as_token') || 'null');
    if (cached && Date.now() < cached.exp - 60000) { state.token = cached.t; state.tokenExpiry = cached.exp; setDriveStatus(true); return resolve(cached.t); }
    if (!interactive) return reject(new Error('Drive not connected'));
    if (!state.settings.clientId) return reject(new Error('Set the Google OAuth Client ID in Settings first'));
    if (!window.google || !google.accounts || !google.accounts.oauth2) return reject(new Error('Google Identity script not loaded yet; retry in a second'));
    state.tokenClient = google.accounts.oauth2.initTokenClient({
      client_id: state.settings.clientId, scope: DRIVE_SCOPE,
      callback: (resp) => {
        if (resp.error) return reject(new Error(`Google auth error: ${resp.error}`));
        state.token = resp.access_token;
        state.tokenExpiry = Date.now() + Number(resp.expires_in || 3600) * 1000;
        sessionStorage.setItem('as_token', JSON.stringify({ t: state.token, exp: state.tokenExpiry }));
        setDriveStatus(true);
        resolve(state.token);
      },
      error_callback: (err) => reject(new Error(`Google auth cancelled: ${err.type || err.message || 'unknown'}`)),
    });
    state.tokenClient.requestAccessToken({ prompt: '' });
  });
}
function setDriveStatus(ok) {
  const el = $('driveStatus');
  el.textContent = ok ? 'Drive: connected' : 'Drive: not connected';
  el.className = `pill ${ok ? 'bg-emerald-900 text-emerald-300' : 'bg-slate-800 text-slate-400'}`;
}

async function drive(path, opts = {}, base = 'https://www.googleapis.com/drive/v3') {
  const token = await getToken();
  const res = await fetch(`${base}${path}`, { ...opts, headers: { Authorization: `Bearer ${token}`, ...(opts.headers || {}) } });
  if (res.status === 401) { state.token = null; sessionStorage.removeItem('as_token'); setDriveStatus(false); throw new Error('Drive session expired - click Connect Drive'); }
  if (!res.ok) throw new Error(`Drive ${res.status}: ${(await res.text()).slice(0, 300)}`);
  return res.status === 204 ? null : res.json();
}
const q = (s) => s.replace(/\\/g, '\\\\').replace(/'/g, "\\'");

async function listFolder(folderId, extra = '') {
  let files = [], pageToken = '';
  do {
    const params = new URLSearchParams({
      q: `'${folderId}' in parents and trashed = false${extra}`, pageSize: '1000', orderBy: 'createdTime desc',
      fields: 'nextPageToken, files(id,name,mimeType,size,createdTime,webViewLink)', supportsAllDrives: 'true', includeItemsFromAllDrives: 'true',
    });
    if (pageToken) params.set('pageToken', pageToken);
    const r = await drive(`/files?${params}`);
    files = files.concat(r.files || []);
    pageToken = r.nextPageToken || '';
  } while (pageToken);
  return files;
}

async function ensureFolder(name, parent) {
  const found = await listFolder(parent, ` and mimeType = '${FOLDER_MIME}' and name = '${q(name)}'`);
  if (found.length) return found[0].id;
  const r = await drive('/files?supportsAllDrives=true', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, mimeType: FOLDER_MIME, parents: [parent] }),
  });
  return r.id;
}

async function ensureFolders(force = false) {
  if (!state.settings.rootId) throw new Error('Set the Drive root folder ID in Settings');
  if (state.settings.folders && !force) return state.settings.folders;
  const cache = { '': state.settings.rootId };
  const out = {};
  for (const [key, path] of Object.entries(STRUCTURE)) {
    let parent = '';
    for (const part of path.split('/')) {
      const cur = parent ? `${parent}/${part}` : part;
      if (!cache[cur]) cache[cur] = await ensureFolder(part, cache[parent]);
      parent = cur;
    }
    out[key] = cache[path];
  }
  state.settings.folders = out;
  saveSettings();
  return out;
}

function xhrUpload(method, url, token, body, contentType, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open(method, url);
    x.setRequestHeader('Authorization', `Bearer ${token}`);
    if (contentType) x.setRequestHeader('Content-Type', contentType);
    x.upload.onprogress = (e) => e.lengthComputable && onProgress && onProgress(e.loaded / e.total);
    x.onload = () => (x.status >= 200 && x.status < 300 ? resolve(JSON.parse(x.responseText || '{}')) : reject(new Error(`Upload ${x.status}: ${x.responseText.slice(0, 200)}`)));
    x.onerror = () => reject(new Error('Network error during upload'));
    x.send(body);
  });
}

async function uploadToDrive(file, folderId, onProgress, name = file.name) {
  const token = await getToken();
  const existing = await listFolder(folderId, ` and name = '${q(name)}'`);
  for (const f of existing) await drive(`/files/${f.id}?supportsAllDrives=true`, { method: 'DELETE' });
  const meta = { name, parents: [folderId] };
  const mime = file.type || 'application/octet-stream';
  const up = 'https://www.googleapis.com/upload/drive/v3/files';
  if (file.size > 5 * 1024 * 1024) {
    const init = await fetch(`${up}?uploadType=resumable&supportsAllDrives=true&fields=id,name,size,webViewLink`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json; charset=UTF-8', 'X-Upload-Content-Type': mime },
      body: JSON.stringify(meta),
    });
    const loc = init.headers.get('Location');
    if (init.ok && loc) return xhrUpload('PUT', loc, token, file, mime, onProgress);
  }
  const boundary = 'as' + Math.random().toString(36).slice(2);
  const body = new Blob([
    `--${boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${JSON.stringify(meta)}\r\n`,
    `--${boundary}\r\nContent-Type: ${mime}\r\n\r\n`, file, `\r\n--${boundary}--`,
  ]);
  return xhrUpload('POST', `${up}?uploadType=multipart&supportsAllDrives=true&fields=id,name,size,webViewLink`, token, body,
    `multipart/related; boundary=${boundary}`, onProgress);
}

// ------------------------------------------------------------------ assets tab
document.querySelectorAll('.dropzone').forEach((dz) => {
  const input = dz.querySelector('input');
  input.addEventListener('change', () => { handleUploads(dz.dataset.kind, [...input.files]); input.value = ''; });
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('drag'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
  dz.addEventListener('drop', (e) => { e.preventDefault(); dz.classList.remove('drag'); handleUploads(dz.dataset.kind, [...e.dataTransfer.files]); });
});

async function handleUploads(kind, files) {
  if (!files.length) return;
  let folders;
  try { folders = await ensureFolders(); } catch (e) { return toast(e.message, 'error'); }
  files.sort((a, b) => a.name.length - b.name.length); // Hero.png before Hero_fight.png so poses attach to Hero
  for (const file of files) {
    if (kind === 'characters' && !/\.(png|webp)$/i.test(file.name)) { toast(`${file.name}: characters must be PNG with transparency`, 'error'); continue; }
    const row = document.createElement('div');
    row.className = 'card py-2';
    row.innerHTML = `<div class="flex text-sm mb-1"><span>${esc(file.name)}</span><span class="ml-auto text-slate-400">${fmtBytes(file.size)}</span></div><div class="progress"><div style="width:0%"></div></div>`;
    $('uploadQueue').appendChild(row);
    const bar = row.querySelector('.progress > div');
    try {
      await uploadToDrive(file, folders[kind], (p) => { bar.style.width = `${Math.round(p * 100)}%`; });
      bar.style.width = '100%';
      bar.style.background = '#10b981';
      if (kind === 'characters') {
        const name = baseCharacterName(stem(file.name));
        if (!state.cast[name]) { state.cast[name] = defaultCast(name); saveCast(); }
      }
      setTimeout(() => row.remove(), 2500);
    } catch (e) {
      bar.style.background = '#ef4444';
      row.insertAdjacentHTML('beforeend', `<div class="msg-error text-xs mt-1">${esc(e.message)}</div>`);
    }
  }
  refreshAssets();
}

async function refreshAssets() {
  try {
    const f = await ensureFolders();
    for (const kind of ['characters', 'backgrounds', 'audio']) {
      const files = (await listFolder(f[kind])).filter((x) => x.mimeType !== FOLDER_MIME);
      state.assets[kind] = files;
      $(`list-${kind}`).innerHTML = files.map((x) => `<li><span class="tag">${esc(stem(x.name))}</span><a href="${esc(x.webViewLink)}" target="_blank" rel="noopener" class="truncate">${esc(x.name)}</a><span class="ml-auto text-slate-500">${fmtBytes(x.size)}</span><button data-del="${x.id}" class="text-red-400 hover:text-red-300" title="Delete">✕</button></li>`).join('') || '<li class="text-slate-500">No files yet</li>';
    }
    document.querySelectorAll('[data-del]').forEach((b) => b.onclick = async () => {
      if (!confirm('Delete this file from Drive?')) return;
      await drive(`/files/${b.dataset.del}?supportsAllDrives=true`, { method: 'DELETE' });
      refreshAssets();
    });
    fillSongSelects();
  } catch (e) { toast(e.message, 'error'); }
}
$('btnRefreshAssets').onclick = refreshAssets;
$('btnConnectDrive').onclick = async () => {
  try { await getToken(true); await ensureFolders(); toast('Google Drive connected', 'ok'); refreshAssets(); } catch (e) { toast(e.message, 'error'); }
};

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

function parseScriptText(text) {
  const ep = { scenes: [], characters: {} };
  const scenes = {}; const order = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith('#') || line.startsWith('//')) continue;
    const m = line.match(/^\[(.*)\]$/);
    if (!m) {
      const h = line.match(/^(title|series|episode|op|ed|bgm)\s*:\s*(.+)$/i);
      if (h) {
        const k = h[1].toLowerCase(); const v = h[2].trim();
        if (k === 'episode') ep.episode_number = parseInt(v.replace(/\D/g, ''), 10) || 1;
        else if (k === 'op') ep.op_song = v; else if (k === 'ed') ep.ed_song = v;
        else if (k === 'bgm') ep.bgm = v.split(',').map((s) => s.trim()).filter(Boolean);
        else ep[k] = v;
      }
      continue;
    }
    let sceneKey = '1'; const e = {};
    for (const f of splitFields(m[1])) {
      const sm = f.match(/^scene\s*[:#]?\s*(\S+)$/i);
      if (sm) { sceneKey = sm[1]; continue; }
      const i = f.indexOf(':');
      if (i < 0) continue;
      const key = FIELD_ALIASES[f.slice(0, i).trim().toLowerCase().replace(/ /g, '_')];
      if (key) e[key] = f.slice(i + 1).trim();
    }
    if (!scenes[sceneKey]) { scenes[sceneKey] = { id: sceneKey, lines: [], actions: [] }; order.push(sceneKey); }
    const sc = scenes[sceneKey];
    if (e.bg) sc.bg = unquote(e.bg);
    if (e.particles) sc.particles = e.particles.toLowerCase();
    if (e.short) sc.short_worthy = truthy(e.short);
    if (e.transition) sc.transition = e.transition.toLowerCase();
    const char = unquote(e.char || 'Narrator');
    const ln = { char, expr: (e.expr || '').toLowerCase() || null, dialogue: unquote(e.dialogue || ''), actions: tags(e.action) };
    ['voice', 'pitch', 'rate'].forEach((k) => { if (e[k]) ln[k] = e[k].trim(); });
    if (e.pose) ln.pose = unquote(e.pose).toLowerCase().replace(/ /g, '_');
    if (e.shot) ln.shot = unquote(e.shot);
    if (e.move) ln.moves = tags(e.move);
    if (e.pause) { const p = parseFloat(e.pause); if (!isNaN(p)) ln.pause = p; }
    sc.lines.push(ln);
    if (!isNarrator(char)) {
      const ch = ep.characters[char] = ep.characters[char] || {};
      ['voice', 'pitch', 'rate'].forEach((k) => { if (e[k] && !ch[k]) ch[k] = e[k].trim(); });
      if (e.pos) ch.position = e.pos.toLowerCase();
      if (e.aura) ch.aura_color = e.aura.trim();
      if (e.flip) ch.flip = truthy(e.flip);
    }
  }
  ep.scenes = order.map((k) => scenes[k]);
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
  if (total > MAX_SECONDS) errors.push(`Estimated runtime ${fmtTime(total)} exceeds the 20:00 cap. Split into two episodes.`);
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

// ------------------------------------------------------------------ GitHub Actions
async function gh(path, opts = {}) {
  const s = state.settings;
  if (!s.ghToken || !s.ghOwner || !s.ghRepo) throw new Error('Set GitHub token, owner and repo in Settings');
  const res = await fetch(`https://api.github.com/repos/${s.ghOwner}/${s.ghRepo}${path}`, {
    ...opts,
    headers: { Authorization: `Bearer ${s.ghToken}`, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', ...(opts.headers || {}) },
  });
  if (!res.ok) {
    const txt = await res.text();
    if (res.status === 404) throw new Error('GitHub 404: check owner/repo/workflow file and that the token can access this repo');
    if (res.status === 401 || res.status === 403) throw new Error(`GitHub ${res.status}: token invalid or missing "Actions: Read and write" permission`);
    throw new Error(`GitHub ${res.status}: ${txt.slice(0, 200)}`);
  }
  return res.status === 204 ? null : res.json();
}

$('btnGenerate').onclick = async () => {
  const btn = $('btnGenerate');
  const r = runValidation(false);
  if (!r) return toast('Fix the script first (Script tab)', 'error');
  if (r.v.errors.length) return toast(r.v.errors[0], 'error');
  btn.disabled = true;
  $('renderLog').innerHTML = '';
  try {
    logRender(`Episode: "${r.ep.title}" - ${r.ep.scenes.length} scenes, est. ${fmtTime(r.v.total)}, ${r.v.shorts} Shorts`);
    const folders = await ensureFolders();
    const slug = r.ep.title.replace(/[^A-Za-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 40) || 'episode';
    const name = `EP${String(r.ep.episode_number).padStart(2, '0')}_${slug}_${Date.now()}.json`;
    logRender('Uploading episode JSON to Drive /Episode_Input/ ...');
    const file = new File([JSON.stringify(r.ep, null, 1)], name, { type: 'application/json' });
    const up = await uploadToDrive(file, folders.input, null, name);
    logRender(`Uploaded ${name} (id ${up.id})`, 'ok');
    const s = state.settings;
    const since = Date.now() - 15000;
    logRender('Triggering GitHub Actions workflow ...');
    await gh(`/actions/workflows/${encodeURIComponent(s.ghWorkflow || 'render_anime.yml')}/dispatches`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ref: s.ghBranch || 'main', inputs: { episode_file_id: up.id, episode_name: name } }),
    });
    logRender('Workflow dispatched. Waiting for the run to appear ...', 'ok');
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

function trackRun(sinceMs) {
  clearInterval(state.pollTimer);
  $('runTracker').classList.remove('hidden');
  let runId = null; let tries = 0;
  const poll = async () => {
    try {
      const s = state.settings;
      if (!runId) {
        const r = await gh(`/actions/workflows/${encodeURIComponent(s.ghWorkflow || 'render_anime.yml')}/runs?per_page=10&event=workflow_dispatch`);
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
        if (run.conclusion === 'success') { toast('Episode + Shorts delivered to Google Drive!', 'ok'); refreshOutputs(); }
        refreshRuns();
      }
    } catch (e) { logRender(e.message, 'error'); }
  };
  poll();
  state.pollTimer = setInterval(poll, 15000);
}

async function refreshRuns() {
  const s = state.settings;
  if (!s.ghToken || !s.ghOwner || !s.ghRepo) return;
  try {
    const r = await gh(`/actions/workflows/${encodeURIComponent(s.ghWorkflow || 'render_anime.yml')}/runs?per_page=8`);
    $('recentRuns').innerHTML = (r.workflow_runs || []).map((run) => {
      const { st, cls } = badge(run);
      return `<li class="flex items-center gap-2"><span class="pill ${cls}">${esc(st)}</span><a class="text-pink-400 underline" target="_blank" rel="noopener" href="${esc(run.html_url)}">#${run.run_number}</a><span class="text-slate-500 text-xs ml-auto">${new Date(run.created_at).toLocaleString()}</span>${run.status !== 'completed' ? `<button data-track="${run.id}" class="text-xs text-amber-400">track</button>` : ''}</li>`;
    }).join('') || '<li class="text-slate-500">No runs yet</li>';
    document.querySelectorAll('[data-track]').forEach((b) => b.onclick = () => trackRun(0));
  } catch (e) { $('recentRuns').innerHTML = `<li class="msg-error">${esc(e.message)}</li>`; }
}

async function refreshOutputs() {
  try {
    const f = await ensureFolders();
    const render = (files, el) => { $(el).innerHTML = files.map((x) => `<li><a href="${esc(x.webViewLink)}" target="_blank" rel="noopener" class="truncate">${esc(x.name)}</a><span class="ml-auto text-slate-500">${fmtBytes(x.size)}</span></li>`).join('') || '<li class="text-slate-500">Empty</li>'; };
    render(await listFolder(f.episodes), 'outEpisodes');
    render(await listFolder(f.shorts), 'outShorts');
    render(await listFolder(f.input), 'outQueue');
  } catch (e) { toast(e.message, 'error'); }
}
$('btnRefreshRuns').onclick = refreshRuns;
$('btnRefreshOutputs').onclick = refreshOutputs;

// ------------------------------------------------------------------ init
(function init() {
  checkSetup();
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
  getToken(false).then(() => refreshAssets()).catch(() => setDriveStatus(false));
})();
