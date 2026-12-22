/* Shared front-end behaviour for both products: the settings drawer, the CLI
   install/sign-in lifecycle, the modal, the drop zone and the prior-runs list.
   Product-specific panels live in clips/vidoc/static/clips.js and
   docs/vidoc_docs/static/docs.js, which may set window.PRODUCT_SETTINGS_FIELDS,
   window.renderRun and window.retryJob before calling refreshRuns(). */
const drawer = document.getElementById('drawer');
const provider = document.getElementById('provider');
const CLI_PROVIDERS = ['claude', 'codex', 'gemini', 'cli'];
// what each CLI is started with; the server has the same table (settings_base.CLI_COMMANDS)
const CLI_COMMANDS = {
  claude: 'claude -p',
  codex: 'codex exec --skip-git-repo-check --sandbox read-only --ephemeral -',
  gemini: 'gemini --skip-trust --output-format text',
};
const CLI_LABELS = { claude: 'Claude CLI', codex: 'Codex CLI', gemini: 'Gemini CLI', cli: 'Custom CLI harness' };
const SHARED_SETTINGS_FIELDS = ['provider', 'model', 'api_key', 'base_url', 'ollama_url', 'cli_command',
                                'whisper_model', 'sample_fps'];
let cliInstalled = false;
let pendingJob = null;

function readableError(data, status) {
  if (!data) return `the server returned no JSON (HTTP ${status})`;
  if (data.error) return data.error;
  if (Array.isArray(data.detail)) return data.detail.map(item => item.msg || String(item)).join('; ');
  if (data.detail) return String(data.detail);
  return `HTTP ${status}`;
}
async function postJSON(url, body) {
  const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                     body: JSON.stringify(body || {}) });
  let data = null;
  try { data = await response.json(); } catch (error) { data = null; }
  if (!response.ok) return { error: readableError(data, response.status), status: response.status };
  return data || { error: readableError(data, response.status) };
}
async function getJSON(url) {
  const response = await fetch(url);
  let data = null;
  try { data = await response.json(); } catch (error) { data = null; }
  if (!response.ok) return { error: readableError(data, response.status), status: response.status };
  return data || { error: readableError(data, response.status) };
}
/* fetch() cannot report upload progress, and these are big files */
function uploadForm(url, body, onProgress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', url);
    request.responseType = 'json';
    request.upload.onprogress = event => {
      if (event.lengthComputable) onProgress(Math.round(100 * event.loaded / event.total));
    };
    request.onload = () => resolve(request.response || { error: `the server returned no JSON (HTTP ${request.status})` });
    request.onerror = () => reject(new Error('the connection dropped'));
    request.send(body);
  });
}
function busy(button, text) {
  button.dataset.label = button.dataset.label || button.textContent;
  button.disabled = true;
  if (text) button.textContent = text;
}
function idle(button) {
  button.disabled = false;
  button.textContent = button.dataset.label || button.textContent;
}
function escapeHtml(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* ---------- which screen we are on ----------
   start: the drop zone and the form. working: a run is going. work: results. */
function setView(view) {
  document.body.dataset.view = view;
}
setView(new URLSearchParams(location.search).get('job') ? 'working' : 'start');
function rememberJob(job) {
  // a refresh, or the link pasted elsewhere, comes back to this run
  history.replaceState(null, '', job ? '/?job=' + encodeURIComponent(job) : '/');
}
let toastTimer = null;
function toast(message) {
  const node = document.getElementById('toast');
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 3500);
}

/* ---------- modal ---------- */
const modal = document.getElementById('modal');
let modalActions = [];
function showModal(title, message, kind = 'error', actions = []) {
  document.getElementById('modalTitle').textContent = title;
  document.getElementById('modalMessage').textContent = message;
  modalActions = actions;
  const row = document.getElementById('modalActions');
  row.hidden = !actions.length;
  row.innerHTML = actions.map((action, index) => `<button type="button"${action.primary ? '' : ' class="ghost"'} data-action="${index}">${action.label}</button>`).join('');
  modal.classList.toggle('error', kind === 'error');
  modal.classList.toggle('ok', kind === 'ok');
  modal.hidden = false;
}
document.getElementById('modalActions').addEventListener('click', event => {
  const button = event.target.closest('[data-action]');
  if (!button) return;
  const action = modalActions[Number(button.dataset.action)];
  if (action) action.run();
});
document.getElementById('modalClose').onclick = () => modal.hidden = true;
modal.addEventListener('click', e => { if (e.target === modal) modal.hidden = true; });

/* ---------- drawer ---------- */
function openDrawer() {
  drawer.classList.add('open');
  document.getElementById('scrim').hidden = false;
}
function closeDrawer() {
  drawer.classList.remove('open');
  document.getElementById('scrim').hidden = true;
}
document.getElementById('settingsButton').onclick = openDrawer;
document.getElementById('modelChip').onclick = openDrawer;
document.getElementById('closeDrawer').onclick = closeDrawer;
document.getElementById('scrim').onclick = closeDrawer;
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if (!modal.hidden) modal.hidden = true;
  else if (drawer.classList.contains('open')) closeDrawer();
});

function showModelChip(settings) {
  const chip = document.getElementById('modelChip');
  const offline = settings.provider === 'stub';
  chip.textContent = offline ? 'Connect an AI'
    : CLI_PROVIDERS.includes(settings.provider) ? CLI_LABELS[settings.provider]
    : settings.model || settings.provider;
  chip.classList.toggle('attention', offline);
  chip.hidden = false;
}

function visible(field, chosen) {
  const list = (field.dataset.providers || '').split(' ');
  return Boolean(field.dataset.always) || list.includes(chosen);
}

function applyProvider() {
  const chosen = provider.value;
  document.querySelectorAll('.field').forEach(field => {
    const shown = visible(field, chosen);
    field.classList.toggle('show', shown);
    field.hidden = !shown;
  });
  const vision = document.getElementById('vision');
  if (vision) vision.disabled = !['ollama', 'openai'].includes(chosen);
  document.getElementById('providerHint').textContent =
    chosen === 'stub' ? 'No AI is used.'
    : CLI_PROVIDERS.includes(chosen) ? 'Uses a subscription you already pay for, through its command-line app.'
    : chosen === 'ollama' ? 'A model running on your own computer.'
    : 'Your own model server, or a hosted API.';
  const command = document.getElementById('cli_command');
  const isDefault = !command.value.trim() || Object.values(CLI_COMMANDS).includes(command.value.trim());
  if (CLI_COMMANDS[chosen] && (isDefault || command.value.trim().split(/\s+/)[0].split('/').pop() !== chosen)) {
    command.value = CLI_COMMANDS[chosen];
  }
  const modelHint = document.getElementById('modelHint');
  if (chosen === 'ollama') modelHint.textContent = 'The model name your Ollama server runs, e.g. qwen2.5.';
  else if (chosen === 'openai') modelHint.textContent = 'The model name the API accepts, e.g. gpt-4o-mini or a self-hosted alias.';
  const heading = document.getElementById('cliHeading'), helper = document.getElementById('cliHelper');
  resetCliPanel();
  if (CLI_PROVIDERS.includes(chosen)) {
    heading.textContent = CLI_LABELS[chosen] + ' sign-in';
    helper.textContent = CLI_LABELS[chosen] + ' runs inside this container and signs in to your own account. It reads text only.';
  }
  refreshAuth();
}
provider.addEventListener('change', applyProvider);

function settingsFields() {
  return SHARED_SETTINGS_FIELDS.concat(window.PRODUCT_SETTINGS_FIELDS || []);
}

async function loadSettings() {
  const settings = await getJSON('/settings');
  for (const key of settingsFields()) {
    const node = document.getElementById(key);
    if (!node) continue;
    if (node.type === 'checkbox') node.checked = settings[key];
    else node.value = settings[key];
  }
  document.getElementById('settingsPath').textContent = settings.path;
  showModelChip(settings);
  if (window.afterSettingsLoaded) window.afterSettingsLoaded(settings);
  applyProvider();
  return settings;
}
loadSettings();

document.getElementById('saveSettings').onclick = async () => {
  const body = new FormData();
  for (const key of settingsFields()) {
    const node = document.getElementById(key);
    if (node) body.append(key, node.value);
  }
  const vision = document.getElementById('vision');
  if (vision && vision.checked) body.append('vision', 'on');
  const formats = document.getElementById('formats');
  if (formats) formats.querySelectorAll('input').forEach(input => { if (input.checked) body.append('formats', input.value); });
  const button = document.getElementById('saveSettings');
  busy(button, 'Saving…');
  try {
    const response = await fetch('/settings', { method: 'POST', body });
    const saved = await response.json();
    if (!response.ok) throw new Error(readableError(saved, response.status));
    document.getElementById('settingsPath').textContent = saved.saved;
    showModelChip(saved.settings);
    closeDrawer();
    toast('Settings saved');
  } catch (error) {
    showModal('Could not save settings', error.message);
  } finally {
    idle(button);
  }
};

/* ---------- prior runs ---------- */
async function refreshRuns() {
  const runs = await getJSON('/history');
  document.getElementById('recent').hidden = !(Array.isArray(runs) && runs.length);
  const render = window.renderRun || (run => `<div class="run"><div class="meta"><strong>${escapeHtml(run.title || run.video)}</strong><br>${escapeHtml(run.created)}</div></div>`);
  document.getElementById('runs').innerHTML = (Array.isArray(runs) && runs.length)
    ? runs.map(render).join('')
    : '<p class="stats">Nothing here yet.</p>';
}
document.getElementById('runs').addEventListener('click', async event => {
  const button = event.target.closest('[data-delete]');
  if (!button) return;
  // two taps, because the run and its files are gone for good
  if (!button.classList.contains('confirm')) {
    button.classList.add('confirm');
    button.textContent = 'Delete for good?';
    setTimeout(() => { button.classList.remove('confirm'); button.textContent = 'Delete'; }, 4000);
    return;
  }
  await fetch('/runs/' + button.dataset.delete, { method: 'DELETE' });
  if (window.runDeleted) window.runDeleted(button.dataset.delete);
  refreshRuns();
});
document.getElementById('runs').addEventListener('error', event => {
  if (event.target.tagName === 'IMG') event.target.remove();   // an old run without a thumbnail
}, true);

/* ---------- CLI auth ---------- */
function setPill(message, kind) {
  const pill = document.getElementById('authStatus');
  pill.textContent = message;
  pill.className = 'pill ' + (kind === 'ok' ? 'ok' : kind === 'error' ? 'error' : 'neutral');
}
function setInlineError(message) {
  const box = document.getElementById('authError');
  if (message) { box.textContent = message; box.hidden = false; }
  else { box.textContent = ''; box.hidden = true; }
}
function syncSignIn() {
  const button = document.getElementById('signInButton');
  button.disabled = !cliInstalled;
  button.title = cliInstalled ? '' : 'Install the CLI first - it is not in this container yet.';
}
function resetCliPanel() {
  document.getElementById('authPanel').hidden = true;
  document.getElementById('authUrl').textContent = '';
  document.getElementById('authUrl').removeAttribute('href');
  setInlineError('');
}

async function refreshAuth() {
  if (!CLI_PROVIDERS.includes(provider.value)) {
    cliInstalled = false;
    setPill('', 'neutral');
    document.getElementById('cliVersion').textContent = '';
    document.getElementById('updateRow').hidden = true;
    return null;
  }
  const result = await getJSON('/auth/status?provider=' + encodeURIComponent(provider.value));
  if (result.error) { setPill(result.error, 'error'); return result; }
  cliInstalled = Boolean(result.installed);
  const kind = result.state === 'signed_in' ? 'ok' : (result.state === 'not_installed' || result.state === 'expired') ? 'error' : 'neutral';
  setPill(result.message, kind);
  document.getElementById('cliVersion').textContent = result.version ? `${result.provider} ${result.version}` : '';
  const row = document.getElementById('updateRow');
  if (result.update_available) {
    row.hidden = false;
    document.getElementById('updateHint').textContent = `Update available: ${result.version} -> ${result.latest}`;
  } else {
    row.hidden = true;
    document.getElementById('updateHint').textContent = (result.installed && result.latest) ? `up to date (${result.latest})` : '';
  }
  syncSignIn();
  return result;
}
refreshAuth();

document.getElementById('checkAuthButton').onclick = async () => {
  const button = document.getElementById('checkAuthButton');
  busy(button, 'checking...');
  try { await refreshAuth(); } finally { idle(button); }
};
async function runInstall(button, version) {
  setInlineError('');
  busy(button, 'starting...');
  let result;
  try {
    result = await postJSON('/auth/install', { provider: provider.value, version: version });
  } catch (error) {
    idle(button); showModal('Install failed', 'The server did not answer: ' + error.message); return;
  }
  idle(button);
  if (result.error) { setInlineError(result.error); showModal('Install failed', result.error); return; }
  busy(button, 'installing...');
  while (true) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    let job;
    try { job = await getJSON('/auth/install/' + result.job); }
    catch (error) { job = { state: 'failed', message: 'lost contact with the installer: ' + error.message }; }
    if (!job || job.state === undefined) {
      job = { state: 'failed', message: (job && job.error) || 'the installer returned no job state' };
    }
    if (job.state === 'running') {
      button.textContent = `Installing... ${job.seconds || 0}s`;
      setPill(job.message, 'neutral');
      continue;
    }
    idle(button);
    if (job.state === 'done') { showModal(version === 'latest' ? 'CLI updated' : 'CLI installed', job.message, 'ok'); }
    else { setInlineError('Install failed: ' + (job.tail || job.message)); showModal('Install failed', job.tail || job.message); }
    await refreshAuth();
    break;
  }
}
document.getElementById('installButton').onclick = () => runInstall(document.getElementById('installButton'), null);
document.getElementById('updateButton').onclick = () => runInstall(document.getElementById('updateButton'), 'latest');
async function waitForSignIn(session, attempts) {
  for (let attempt = 0; attempt < attempts; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    const status = await getJSON('/auth/login/' + session);
    if (status.state === undefined) {
      setInlineError('Sign-in failed: ' + (status.error || 'the sign-in session returned no state'));
      break;
    }
    if (status.state === 'done') {
      if (status.ok) {
        setPill('Signed in.', 'ok');
        if (pendingJob) { showModal('Connected', 'Sign-in renewed. Run the job again?', 'ok', [{ label: 'Try again', primary: true, run: () => retryPendingJob() }]); }
        else { showModal('Connected', 'You are signed in. Save the settings and you are ready to go.', 'ok'); }
      } else { setInlineError('Sign-in failed: ' + (status.output || 'the CLI rejected the code')); showModal('Sign-in failed', status.output || 'the CLI rejected the code'); }
      break;
    }
    setPill(status.message, 'neutral');
  }
  await refreshAuth();
}
document.getElementById('signInButton').onclick = async () => {
  const panel = document.getElementById('authPanel');
  const button = document.getElementById('signInButton');
  setInlineError('');
  busy(button, 'starting sign-in...');
  try {
    const result = await postJSON('/auth/login', { provider: provider.value });
    if (result.error) { setInlineError('Sign-in failed: ' + result.error); showModal('Sign-in failed', result.error); return; }
    if (!result.url) { setInlineError('Sign-in failed: the CLI printed no link yet. Try again in a moment.'); return; }
    document.getElementById('authUrl').href = result.url;
    document.getElementById('authUrl').textContent = result.url;
    panel.hidden = false;
    document.getElementById('deviceCodeStep').hidden = !result.device_code;
    document.getElementById('pasteCodeStep').hidden = Boolean(result.device_code);
    document.getElementById('deviceCode').textContent = result.device_code || '';
    if (result.device_code) { waitForSignIn(result.session, 450); return; }
    document.getElementById('authSubmit').onclick = async () => {
      const submit = document.getElementById('authSubmit');
      busy(submit, 'submitting...');
      try {
        const answer = await postJSON('/auth/login/' + result.session, { code: document.getElementById('authCode').value });
        if (answer.error) { setInlineError('Sign-in failed: ' + answer.error); showModal('Sign-in failed', answer.error); return; }
        setPill(answer.message, 'neutral');
        await waitForSignIn(result.session, 30);
      } finally {
        idle(submit);
      }
    };
  } finally {
    idle(button);
    syncSignIn();
  }
};

function openSignInAgain() {
  modal.hidden = true;
  openDrawer();
  if (pendingJob && CLI_PROVIDERS.includes(pendingJob.provider)) {
    provider.value = pendingJob.provider;
    applyProvider();
  }
  document.getElementById('cliSteps').scrollIntoView({ block: 'start' });
  refreshAuth();
}
function retryPendingJob() {
  if (!window.retryJob || !pendingJob) return;
  window.retryJob(pendingJob.job);
}
function offerReconnect(job) {
  pendingJob = job;
  const name = CLI_LABELS[job.provider] || job.provider;
  showModal('Your ' + name + ' sign-in has expired',
    job.error + ' - the parts of this run already on disk are reused, so running it again is quick.',
    'error', [{ label: 'Sign in again', primary: true, run: openSignInAgain },
              ...(window.retryJob ? [{ label: 'Try the run again', run: () => retryPendingJob() }] : [])]);
}

/* ---------- drop zone + pre-flight checks ---------- */
const dropZone = document.getElementById('drop'), fileInput = document.getElementById('file');
const DROP_TITLE = document.getElementById('fileName').textContent;
const DROP_HINT = document.getElementById('fileHint').textContent;
let thumbUrl = null;

function showChosenFile() {
  const file = fileInput.files[0];
  const thumb = document.getElementById('fileThumb');
  if (thumbUrl) { URL.revokeObjectURL(thumbUrl); thumbUrl = null; }
  thumb.hidden = true;
  dropZone.classList.toggle('has-file', Boolean(file));
  document.getElementById('fileName').textContent = file ? file.name : DROP_TITLE;
  document.getElementById('fileHint').textContent = file ? `${fileSize(file.size)} · click to choose another` : DROP_HINT;
  if (!file) return;
  thumbUrl = URL.createObjectURL(file);
  thumb.onloadeddata = () => { thumb.hidden = false; };   // stays hidden if the browser cannot decode it
  thumb.src = thumbUrl + '#t=1';
}
function fileSize(bytes) {
  return bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + ' GB' : Math.max(0.1, bytes / 1e6).toFixed(1) + ' MB';
}
fileInput.addEventListener('change', showChosenFile);
dropZone.addEventListener('dragover', event => { event.preventDefault(); dropZone.classList.add('on'); });
dropZone.addEventListener('dragleave', event => {
  if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove('on');
});
dropZone.addEventListener('drop', event => {
  event.preventDefault();
  dropZone.classList.remove('on');
  if (!event.dataTransfer.files.length) return;
  fileInput.files = event.dataTransfer.files;
  showChosenFile();
});
// a near miss must not make the browser navigate away to the video
for (const name of ['dragover', 'drop']) window.addEventListener(name, event => event.preventDefault());

function checkedSettings(settings) {
  if (settings.provider === 'openai' && !settings.api_key && settings.base_url.includes('api.openai.com'))
    return 'OpenAI needs an API key. Add one in Settings, or point the base URL at your own model server.';
  if (settings.provider === 'cli' && !settings.cli_command)
    return 'The custom CLI has no command yet. Open Settings and set it, e.g. claude -p.';
  if (settings.provider === 'ollama' && !settings.ollama_url)
    return 'Ollama provider selected but no Ollama URL is set.';
  return null;
}
function videoIsUsable(file) {
  if (!file) return 'Drop a video on the page, or click the box to choose one.';
  if (!/\.(mp4|webm|mkv|mov|avi|m4v|ogv)$/i.test(file.name))
    return 'This expects mp4, webm, mkv, mov or avi. That file is ' + file.name + '.';
  if (file.size < 1024) return file.name + ' has no data. Re-export or copy the file again.';
  return null;
}
