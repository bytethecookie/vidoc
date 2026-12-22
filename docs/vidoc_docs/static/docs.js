/* vidoc-docs UI: the type cards, format chips, the background run + stepper, the inline
   preview, downloads and the prior-runs list. The drawer, modal and CLI sign-in flow are
   shared with the Clips app (core/vidoc_core/static/shared.js). */
window.PRODUCT_SETTINGS_FIELDS = ['padding', 'max_frames', 'crop_mode', 'vision', 'formats'];

const DOC_STAGES = ['keyframes', 'transcript', 'regions', 'writing', 'cropping', 'rendering'];
const FORMATS = ['markdown', 'html', 'pdf', 'docx'];
let docJob = null;

const FORMAT_NAMES = { markdown: 'Markdown', html: 'Web page', pdf: 'PDF', docx: 'Word' };

window.renderRun = run => {
  const image = run.assets && run.assets[0] ? `<img src="/assets/${run.job}/${encodeURIComponent(run.assets[0])}" alt="" loading="lazy">` : '';
  return `<div class="run">${image}
    <div class="meta"><strong>${escapeHtml(run.title || run.video)}</strong>
    ${escapeHtml(run.doc_type || '')} · ${run.steps || 0} step${run.steps === 1 ? '' : 's'} · ${escapeHtml(run.created || '')}</div>
    <div class="run-actions"><a class="button ghost open-run" href="/?job=${run.job}">Open</a>
    <button type="button" class="ghost" data-delete="${run.job}">Delete</button></div></div>`;
};
window.runDeleted = job => { if (docJob === job) location.href = '/'; };

window.retryJob = async jobId => {
  modal.hidden = true;
  document.getElementById('stats').textContent = 'Trying again. The slow parts are reused.';
  setView('working');
  let answer;
  try { answer = await postJSON('/retry/' + jobId, {}); }
  catch (error) { showModal('Retry failed', 'The pipeline did not respond: ' + error.message); return; }
  if (answer.error) {
    document.getElementById('stats').textContent = '';
    setView('start');
    if (answer.kind === 'auth') offerReconnect(answer);
    else showModal('Retry failed', answer.error);
    return;
  }
  showModal('Done', `${answer.title}: ${answer.steps} steps, ${answer.crops} cropped screenshots. Keyframes, transcript and OCR were reused from the failed run.`, 'ok');
  pendingJob = null;
  await showDocument(answer);
  document.getElementById('stats').textContent = `${answer.steps} steps, ${answer.crops} crops in ${answer.seconds}s (reused ${answer.reused_stages.join(', ')})`;
  refreshRuns();
};

/* ---------- type cards <-> the doc_type select ---------- */
function setDocType(type) {
  document.getElementById('doc_type').value = type;
  document.querySelectorAll('.type-card').forEach(card => {
    card.setAttribute('aria-pressed', card.dataset.docType === type ? 'true' : 'false');
  });
}
document.getElementById('typeCards').addEventListener('click', event => {
  const card = event.target.closest('.type-card');
  if (card) setDocType(card.dataset.docType);
});
document.getElementById('doc_type').addEventListener('change', event => setDocType(event.target.value));

/* ---------- format chips mirror the drawer's Outputs checkboxes ---------- */
function syncFormatChips() {
  const boxes = document.querySelectorAll('#formats input');
  document.querySelectorAll('.format-chip').forEach(chip => {
    const box = [...boxes].find(input => input.value === chip.dataset.format);
    const on = box ? box.checked : false;
    chip.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
}
document.getElementById('formatChips').addEventListener('click', event => {
  const chip = event.target.closest('.format-chip');
  if (!chip) return;
  const box = [...document.querySelectorAll('#formats input')].find(input => input.value === chip.dataset.format);
  if (box) box.checked = !box.checked;
  chip.setAttribute('aria-pressed', box && box.checked ? 'true' : 'false');
});
window.afterSettingsLoaded = syncFormatChips;

/* ---------- the run ---------- */
function setStage(stage, percent) {
  const progress = document.getElementById('docProgress');
  progress.hidden = false;
  const currentIndex = DOC_STAGES.indexOf(stage);
  progress.querySelectorAll('.stage').forEach((node, index) => {
    node.classList.toggle('done', currentIndex > index || stage === 'done');
    node.classList.toggle('active', index === currentIndex);
  });
  const stats = document.getElementById('stats');
  stats.textContent = stage === 'done' ? '' : stage === 'queued' ? 'Starting…' : `${percent || 0}% done`;
}

async function showDocument(state) {
  docJob = state.job;
  rememberJob(docJob);
  setView('work');
  document.getElementById('docResultTitle').textContent = state.title || state.video || 'Document';
  document.getElementById('docResultStats').textContent =
    `${state.steps || 0} steps, ${state.crops || 0} cropped screenshots`;
  document.getElementById('docDownloads').innerHTML = Object.keys(state.outputs || {}).length
    ? Object.keys(state.outputs).map(format => `<a class="button" href="/download/${state.job}/${format}">${FORMAT_NAMES[format] || escapeHtml(format)}</a>`).join('')
    : '<span class="stats">No files were written</span>';
  const preview = document.getElementById('docPreview');
  const check = await fetch(`/runs/${state.job}/preview`);
  if (check.ok) {
    preview.src = `/runs/${state.job}/preview`;
    preview.hidden = false;
  } else {
    preview.removeAttribute('src');
    preview.hidden = true;
  }
  document.getElementById('docResult').hidden = false;
  document.getElementById('openPreview').hidden = false;
  setStage('done', 100);
  document.getElementById('docProgress').hidden = true;
  document.getElementById('stats').textContent = '';
}

/* Follow a run to its end, however long the video is. */
async function pollDocument(job, first) {
  let state = first, misses = 0;
  while (true) {
    if (!state) {
      try { state = await getJSON('/convert/' + job); } catch (error) { state = {}; }
    }
    if (state.state === undefined) {      // a dropped connection is not a failed run
      if (++misses > 40) { showModal('Lost contact', state.error || 'The vidoc server is not answering.'); return null; }
    } else {
      misses = 0;
      if (state.state !== 'running') break;
      setView('working');
      setStage(state.stage, state.percent);
    }
    await new Promise(resolve => setTimeout(resolve, 700));
    state = null;
  }
  refreshRuns();
  if (state.state === 'failed') {
    document.getElementById('docProgress').hidden = true;
    document.getElementById('stats').textContent = '';
    rememberJob(null);
    setView('start');
    if (state.kind === 'auth') offerReconnect(state);
    else showModal('Could not write the document', state.error || 'Something went wrong.', 'error',
      [{ label: 'Try again', primary: true, run: () => window.retryJob(job) }]);
    return state;
  }
  await showDocument(state);
  return state;
}

document.getElementById('openPreview').onclick = event => {
  const wide = document.getElementById('panelDocs').classList.toggle('wide');
  event.target.textContent = wide ? 'Normal width' : 'Full width';
};

document.getElementById('copyMarkdown').onclick = async () => {
  const result = document.getElementById('copyResult');
  if (!docJob) { result.textContent = 'Nothing to copy yet'; return; }
  try {
    const text = await (await fetch(`/download/${docJob}/markdown`)).text();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      result.textContent = 'Copied to the clipboard';
    } else {
      const box = document.createElement('textarea');
      box.value = text;
      document.body.appendChild(box);
      box.select();
      const ok = document.execCommand('copy');
      box.remove();
      result.textContent = ok ? 'Copied to the clipboard' : 'Your browser would not copy it. Download the Markdown instead.';
    }
  } catch (error) {
    result.textContent = 'could not read the Markdown: ' + error.message;
  }
};

document.getElementById('convertForm').addEventListener('submit', async event => {
  event.preventDefault();
  const file = document.getElementById('file').files[0];
  const problem = videoIsUsable(file);
  if (problem) { showModal('Choose a video first', problem); return; }

  const settings = await getJSON('/settings');
  const check = checkedSettings(settings);
  if (check) { showModal('Check your settings', check); return; }

  const button = document.getElementById('convertButton');
  busy(button, 'Uploading…');
  const body = new FormData();
  body.append('video', file);
  body.append('doc_type', document.getElementById('doc_type').value);
  body.append('title', document.getElementById('title').value);
  body.append('style', document.getElementById('style').value);
  document.querySelectorAll('.format-chip[aria-pressed="true"]').forEach(chip => body.append('formats', chip.dataset.format));

  let answer;
  try {
    answer = await fetch('/convert', { method: 'POST', body }).then(response => response.json());
  } catch (error) {
    idle(button);
    showModal('Conversion failed', 'The pipeline did not respond: ' + error.message);
    return;
  }
  idle(button);
  if (answer.error) {
    document.getElementById('stats').textContent = '';
    if (answer.kind === 'auth') offerReconnect(answer);
    else showModal('Conversion failed', answer.error);
    return;
  }
  if (answer.state === 'running') {
    document.getElementById('docResult').hidden = true;
    setView('working');
    setStage('queued', 0);
    docJob = answer.job;
    rememberJob(docJob);
    window.scrollTo(0, 0);
    await pollDocument(answer.job);
    return;
  }
  // the synchronous shape (sync=1) still returns the finished entry
  showDocument(answer);
  refreshRuns();
});

/* opening a document from the history list: ?job=<id> shows it in the preview */
async function loadExisting(job) {
  const state = await getJSON('/convert/' + job);
  if (state.state === undefined && !state.outputs) {
    rememberJob(null);
    setView('start');
    toast('That run is no longer here');
    return;
  }
  if (state.state === 'running' || state.state === 'failed') await pollDocument(job, state);
  else await showDocument(state);
}
const urlJob = new URLSearchParams(location.search).get('job');
if (urlJob) loadExisting(urlJob);

refreshRuns();
