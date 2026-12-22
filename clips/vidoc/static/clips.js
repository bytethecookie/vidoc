/* Clips product UI: search, the clip list, the preview, trim, captions, shape and export. */
window.PRODUCT_SETTINGS_FIELDS = ['clip_chunk_chars', 'caption_accent', 'names_terms'];

let clipJob = null, clipState = null, playing = null, loopClip = false;
let clipDuration = 0, exportId = null, captionStyle = 'none', captionPreviewTimer = null;
let aspect = 'original', framing = 'smart', cropTimer = null;
let captionPosition = 'auto', captionOffset = 0;
let captionAccent = '#ffd43b', liveLines = [], cropPosition = [50, 50], sourceRatio = 16 / 9;
let editsVersion = 0;
const dirtyLines = new Map();
const saveTimers = new Map();
let captionReloadTimer = null;

const $ = id => document.getElementById(id);
const PLAY_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M8 5.2v13.6a.8.8 0 0 0 1.2.7l11-6.8a.8.8 0 0 0 0-1.4l-11-6.8A.8.8 0 0 0 8 5.2z"/></svg>';

window.afterSettingsLoaded = settings => {
  $('clipNames').value = settings.names_terms || '';
  captionAccent = settings.caption_accent || captionAccent;
  if (!captionAccent.startsWith('#')) captionAccent = '#' + captionAccent;
  $('accentPicker').value = captionAccent;
  document.documentElement.style.setProperty('--caption-accent', captionAccent);
};
$('accentPicker').addEventListener('input', event => { $('caption_accent').value = event.target.value; });
$('caption_accent').addEventListener('input', event => {
  if (/^#[0-9a-f]{6}$/i.test(event.target.value)) $('accentPicker').value = event.target.value;
});
$('saveSettings').addEventListener('click', () => {
  captionAccent = $('accentPicker').value;
  document.documentElement.style.setProperty('--caption-accent', captionAccent);
  setTimeout(refreshStage, 800);      // once the new colour is saved
});

window.renderRun = run => `<div class="run">
  <a href="/?job=${run.job}" tabindex="-1" aria-hidden="true"><img src="/clips/${run.job}/thumb/c1" alt="" loading="lazy"></a>
  <div class="meta"><strong>${escapeHtml(runName(run))}</strong>
  ${run.clip_count || 0} clip${run.clip_count === 1 ? '' : 's'} · ${escapeHtml(run.created || '')}</div>
  <div class="run-actions"><a class="button ghost" href="/?job=${run.job}">Open</a>
  <button type="button" class="ghost" data-delete="${run.job}">Delete</button></div></div>`;

function runName(run) {
  return String(run.title || run.video || 'Your clips').replace(/\.[a-z0-9]{2,4}$/i, '');
}

window.runDeleted = job => {
  if (clipJob === job) location.href = '/';
};

window.retryJob = jobId => {
  if (!jobId) return;
  modal.hidden = true;
  const state = clipState || {};
  searchAgain(jobId, { ...(state.params || clipParams()), names_terms: $('clipNames').value.trim() });
};

function mmss(seconds) {
  seconds = Math.max(0, Number(seconds) || 0);
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
}

document.getElementById('countMinus').onclick = () => {
  const input = document.getElementById('clipCount');
  input.value = Math.max(1, (Number(input.value) || 5) - 1);
};
document.getElementById('countPlus').onclick = () => {
  const input = document.getElementById('clipCount');
  input.value = Math.min(15, (Number(input.value) || 5) + 1);
};
document.getElementById('clipLength').addEventListener('change', event => {
  if (event.target.value === 'custom') {
    document.getElementById('clipAdvanced').open = true;
    return;
  }
  const [min, max] = event.target.value.split('-');
  document.getElementById('clipMin').value = min;
  document.getElementById('clipMax').value = max;
});

function clipParams() {
  return {
    count: Math.min(15, Math.max(1, Number(document.getElementById('clipCount').value) || 5)),
    min_len: Number(document.getElementById('clipMin').value) || 20,
    max_len: Number(document.getElementById('clipMax').value) || 90,
    brief: document.getElementById('brief').value.trim(),
  };
}

function setStage(stage, percent) {
  const progress = $('progress');
  progress.hidden = false;
  const order = ['transcribing', 'finding_moments', 'preparing_previews'];
  const currentIndex = order.indexOf(stage);
  progress.querySelectorAll('.stage').forEach((node, index) => {
    node.classList.toggle('done', currentIndex > index || stage === 'done');
    node.classList.toggle('active', index === currentIndex);
  });
  $('stats').textContent = stage === 'done' ? '' : stage === 'queued' ? 'Starting…' : `${percent || 0}% done`;
}

function sentence(text) {
  text = String(text).trim();
  return text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? '' : '.');
}

function noticeFor(state) {
  const notice = document.getElementById('notice');
  const warnings = state.warnings || [];
  if (!warnings.length && !state.error) { notice.hidden = true; return; }
  const heuristic = (state.clips || []).some(clip => clip.source === 'heuristic');
  let text;
  if (state.error) {
    text = state.error;
  } else if (state.provider === 'stub' && heuristic) {
    text = 'These picks only come from pauses in the speech. Connect an AI and it will choose by what is actually said.';
  } else {
    text = warnings.map(sentence).join(' ');
  }
  notice.innerHTML = escapeHtml(text) + ' <button type="button" class="linklike" id="noticeSettings">Open settings</button>';
  notice.className = 'notice warn';
  notice.hidden = false;
}

function renderClips(state) {
  const grid = $('clipGrid');
  const clips = state.clips || [];
  clipState = state;
  clipDuration = Number(state.duration) || 0;
  $('refind').hidden = !clipJob;
  $('runTitle').textContent = runName(state);
  $('progress').hidden = true;
  setView('work');
  if (!clips.length) {
    grid.innerHTML = '<p class="stats">No clips found. Try a shorter length, or a different description.</p>';
    $('kept').hidden = true;
    $('exportBar').hidden = true;
    $('fixWord').hidden = true;
    openSearch(true);
    return;
  }
  openSearch(false);
  grid.innerHTML = clips.map(clip => `
    <article class="clip" data-id="${clip.id}" data-start="${clip.start}" data-end="${clip.end}" data-title="${escapeHtml(clip.title || 'Clip')}">
      <div class="clip-media">
        <img src="/clips/${state.job}/thumb/${clip.id}" alt="">
        <span class="crop-box" hidden aria-hidden="true"></span>
        <span class="score" title="Score out of 100">${clip.score}</span>
        <button type="button" class="play" aria-label="Play ${escapeHtml(clip.title || 'this clip')}">${PLAY_ICON}</button>
      </div>
      <div class="clip-body">
        <div class="clip-top">
          <h3><button type="button" class="clip-select" aria-expanded="false">${escapeHtml(clip.title || 'Clip')}</button></h3>
          <label class="check-inline keep-label"><input type="checkbox" class="keep" checked aria-label="Export this clip"> Export</label>
        </div>
        <p class="hook">${escapeHtml(clip.hook || '')}</p>
        <p class="range"><span class="dur">${Math.round(clip.end - clip.start)}s</span>
          <span class="range-time">${mmss(clip.start)} - ${mmss(clip.end)}</span></p>
        <p class="cut-status" hidden></p>
      </div>
      <div class="clip-detail">
        <div class="trim">
          <div class="trim-side">
            <span class="trim-label">Start</span>
            <button type="button" class="nudge" data-nudge="start" data-delta="-0.5" aria-label="Start half a second earlier">−0.5</button>
            <input class="trim-start" type="text" value="${trimValue(clip.start)}" aria-label="Clip start, minutes and seconds">
            <button type="button" class="nudge" data-nudge="start" data-delta="0.5" aria-label="Start half a second later">+0.5</button>
          </div>
          <div class="trim-side">
            <span class="trim-label">End</span>
            <button type="button" class="nudge" data-nudge="end" data-delta="-0.5" aria-label="End half a second earlier">−0.5</button>
            <input class="trim-end" type="text" value="${trimValue(clip.end)}" aria-label="Clip end, minutes and seconds">
            <button type="button" class="nudge" data-nudge="end" data-delta="0.5" aria-label="End half a second later">+0.5</button>
          </div>
        </div>
        <p class="trim-error" role="alert" hidden></p>
        <div class="focus" hidden>
          <span class="trim-label">Left or right</span>
          <input class="focus-x" type="range" min="0" max="100" value="50" aria-label="Horizontal focus of the crop window">
          <span class="focus-y-wrap" hidden>
            <span class="trim-label">Up or down</span>
            <input class="focus-y" type="range" min="0" max="100" value="50" aria-label="Vertical focus of the crop window">
          </span>
        </div>
        <details class="captions" data-clip="${clip.id}">
          <summary>Edit the words <span class="cap-count"></span></summary>
          <p class="cap-save" role="status"></p>
          <div class="caption-lines"></div>
          <div class="cap-tools">
            <button type="button" class="ghost cap-reset">Undo all edits</button>
            <span class="cap-hint">Changes save as you type.</span>
          </div>
        </details>
        ${clip.reason ? `<details class="why"><summary>Why this moment</summary><p>${escapeHtml(clip.reason)}</p></details>` : ''}
      </div>
    </article>`).join('');
  $('zipLink').hidden = true;
  $('exportProgress').textContent = '';
  selectCard(grid.querySelector('.clip'));
  updateKept();
}

/* ---------- the selected clip, shown in the preview ---------- */
function selectedCard() {
  return document.querySelector('.clip.selected');
}
function selectCard(card) {
  if (!card || card.classList.contains('selected')) return;
  if (playing && playing.card !== card) stopPlaying();
  document.querySelectorAll('.clip').forEach(other => {
    other.classList.toggle('selected', other === card);
    other.querySelector('.clip-select').setAttribute('aria-expanded', other === card ? 'true' : 'false');
  });
  $('playerRange').textContent = card.dataset.title;
  refreshStage(0);
  scheduleCropBoxes();
}

const ASPECT_RATIOS = { '9:16': 9 / 16, '4:5': 4 / 5, '1:1': 1, '16:9': 16 / 9 };
function sizeStage() {
  $('stageFrame').style.setProperty('--ar', (ASPECT_RATIOS[aspect] || sourceRatio).toFixed(4));
  $('stageFrame').classList.toggle('fit', aspect !== 'original' && framing === 'fit');
}

/* The still in the preview is a real frame through the export's own filters. */
function refreshStage(delay = 300) {
  const card = selectedCard();
  if (!clipJob || !card) return;
  sizeStage();
  clearTimeout(captionPreviewTimer);
  captionPreviewTimer = setTimeout(() => {
    const range = currentRange(card);
    const url = previewUrl(card.dataset.id, captionStyle, focusOf(card), range.start, range.end);
    const image = $('stageImage');
    if (image.getAttribute('src') === url) return;
    $('stageFrame').classList.add('loading');
    image.src = url;
  }, delay);
}
for (const outcome of ['load', 'error']) {
  $('stageImage').addEventListener(outcome, () => {
    $('stageFrame').classList.remove('loading');
    if (outcome === 'load' && aspect === 'original') {
      sourceRatio = $('stageImage').naturalWidth / $('stageImage').naturalHeight || sourceRatio;
      sizeStage();
    }
  });
}

function updateKept() {
  const cards = document.querySelectorAll('.clip');
  const kept = [...cards].filter(card => card.querySelector('.keep').checked);
  const seconds = kept.reduce((sum, card) => sum + Math.max(0, Number(card.dataset.end) - Number(card.dataset.start)), 0);
  cards.forEach(card => card.classList.toggle('dropped', !card.querySelector('.keep').checked));
  const node = document.getElementById('kept');
  node.hidden = !cards.length;
  node.textContent = `${cards.length} clip${cards.length === 1 ? '' : 's'} found, ${kept.length} ticked to export`;
  $('exportBar').hidden = !cards.length;
  document.getElementById('fixWord').hidden = !cards.length;
  document.getElementById('exportSummary').textContent = kept.length
    ? `${kept.length} clip${kept.length > 1 ? 's' : ''}, ${mmss(Math.round(seconds))} in all`
    : 'No clips ticked';
  $('exportButton').disabled = !kept.length;
  refreshStage();
  scheduleCropBoxes();
}

/* ---------- playing ---------- */
async function playClip(card, from) {
  selectCard(card);
  const { start, end } = currentRange(card);
  const video = $('sourceVideo'), source = `/source/${clipJob}`;
  playing = { start, end, card };
  $('player').hidden = false;
  $('stageFrame').classList.add('playing');
  document.querySelector('.stage-area').classList.add('playing');
  $('playerRange').textContent = `${mmss(start)} - ${mmss(end)} · ${card.dataset.title || ''}`;
  document.querySelector('.stage-area').scrollIntoView({ block: 'nearest' });
  if (video.getAttribute('src') !== source) video.src = source;
  loadLiveCaptions(card);
  const go = () => { video.currentTime = Math.max(start, from == null ? start : from); };
  // iOS ignores a seek made before it knows the video, and needs play() inside the tap
  if (video.readyState >= 1) go();
  else video.addEventListener('loadedmetadata', go, { once: true });
  try { await video.play(); } catch (error) { /* the browser wants another tap; the frame stays */ }
}
function stopPlaying() {
  playing = null;
  $('sourceVideo').pause();
  $('player').hidden = true;
  $('stageFrame').classList.remove('playing');
  document.querySelector('.stage-area').classList.remove('playing');
  $('playerRange').textContent = selectedCard() ? selectedCard().dataset.title : '';
}
$('stagePlay').onclick = () => { if (selectedCard()) playClip(selectedCard()); };
$('sourceVideo').addEventListener('click', event => {
  if (event.target.paused && playing && event.target.currentTime >= playing.end - 0.05) event.target.currentTime = playing.start;
  if (event.target.paused) event.target.play(); else event.target.pause();
});

/* Captions while playing are drawn by the page: same words, font and place as the export. */
const LIVE_SIZE = { pop: 0.098, clean: 0.066, box: 0.058, minimal: 0.05 };
async function loadLiveCaptions(card) {
  const node = $('liveCaption');
  liveLines = [];
  node.textContent = '';
  if (captionStyle === 'none') return;
  const data = await getJSON(`/clips/${clipJob}/captions?${captionQuery(card)}`);
  if (data.error || !playing || playing.card !== card) return;
  liveLines = (data.lines || []).filter(line => !line.deleted);
  node.className = 'live-caption ' + captionStyle;
  node.style.setProperty('--cap-size', LIVE_SIZE[captionStyle]);
  const ratio = ASPECT_RATIOS[aspect] || sourceRatio, portrait = 1 / ratio >= 1.5;
  const low = captionStyle === 'pop' ? 30 : captionStyle === 'minimal' ? (portrait ? 25 : 10) : (portrait ? 22 : 8);
  node.style.top = node.style.bottom = node.style.transform = '';
  if (captionPosition === 'top') node.style.top = Math.max(0, (portrait ? 10 : 6) - captionOffset) + '%';
  else if (captionPosition === 'middle') { node.style.top = (50 - captionOffset) + '%'; node.style.transform = 'translateY(-50%)'; }
  else node.style.bottom = Math.max(0, (captionPosition === 'auto' ? low : (portrait ? 22 : 8) + captionOffset)) + '%';
}
function drawLiveCaption(time) {
  const node = $('liveCaption');
  const line = liveLines.find(item => item.source_start <= time && time < item.source_end);
  if (!line) { node.textContent = ''; node.dataset.key = ''; return; }
  const words = line.text.split(/\s+/).filter(Boolean);
  let active = -1;
  if (captionStyle === 'pop') {      // share the line's time out by word length
    const total = words.reduce((sum, word) => sum + word.length, 0) || 1;
    let edge = line.source_start;
    active = words.findIndex(word => (edge += (line.source_end - line.source_start) * word.length / total) > time);
  }
  const key = line.id + ':' + active;
  if (node.dataset.key === key) return;
  node.dataset.key = key;
  const text = document.createElement('span');
  text.className = 'line';
  words.forEach((word, index) => {
    if (index) text.append(' ');
    if (index !== active) { text.append(word); return; }
    const lit = document.createElement('i');
    lit.textContent = word;
    text.append(lit);
  });
  node.replaceChildren(text);
}

$('clipGrid').addEventListener('click', event => {
  if (event.target.id === 'noticeSettings') return;
  const play = event.target.closest('.play');
  if (play) { playClip(play.closest('.clip')); return; }
  const card = event.target.closest('.clip');
  if (card && !event.target.closest('.keep-label, a')) selectCard(card);
  const nudge = event.target.closest('.nudge');
  if (nudge) {
    const card = nudge.closest('.clip');
    const range = currentRange(card);
    const delta = Number(nudge.dataset.delta);
    if (nudge.dataset.nudge === 'start') setRange(card, range.start + delta, range.end);
    else setRange(card, range.start, range.end + delta);
    return;
  }
});
document.getElementById('notice').addEventListener('click', event => {
  if (event.target.id === 'noticeSettings') openDrawer();
});
document.getElementById('sourceVideo').addEventListener('timeupdate', function () {
  if (!playing) return;
  highlightPlayingLine(this.currentTime);
  drawLiveCaption(this.currentTime);
  if (this.currentTime >= playing.end) {
    if (loopClip) { this.currentTime = playing.start; }
    else this.pause();
  }
});
document.getElementById('loopClip').addEventListener('change', event => { loopClip = event.target.checked; });
$('stopPlayer').onclick = stopPlaying;
function highlightPlayingLine(time) {
  const card = playing && playing.card;
  if (!card) return;
  card.querySelectorAll('.caption-line').forEach(row => {
    row.classList.toggle('now',
      Number(row.dataset.sourceStart) <= time && time < Number(row.dataset.sourceEnd));
  });
}

function handleTrim(event) {
  if (event.target.classList.contains('trim-start') || event.target.classList.contains('trim-end')) {
    const card = event.target.closest('.clip');
    setRange(card, parseTime(card.querySelector('.trim-start').value), parseTime(card.querySelector('.trim-end').value));
  }
}
document.getElementById('clipGrid').addEventListener('change', event => {
  if (event.target.classList.contains('keep')) updateKept();
  else handleTrim(event);
});
document.getElementById('clipGrid').addEventListener('input', handleTrim);

function parseTime(text) {
  text = String(text == null ? '' : text).trim();
  const match = text.match(/^(\d+):([0-5]?\d)(?:[.,](\d+))?$/);
  if (match) return Number(match[1]) * 60 + Number(match[2]) + (match[3] ? Number(match[3]) / 10 : 0);
  if (/^\d+(?:[.,]\d+)?$/.test(text)) return Number(text.replace(',', '.'));
  return null;
}

function trimError(card, message) {
  const node = card.querySelector('.trim-error');
  node.textContent = message;
  node.hidden = !message;
}

function setRange(card, start, end) {
  if (start == null || end == null || Number.isNaN(start) || Number.isNaN(end)) {
    trimError(card, 'Type a time like 1:23.');
    return false;
  }
  if (clipDuration) { start = Math.min(start, clipDuration); end = Math.min(end, clipDuration); }
  start = Math.max(0, start);
  end = Math.max(0, end);
  if (end - start < 1) {
    trimError(card, 'A clip has to be at least a second long.');
    return false;
  }
  trimError(card, '');
  card.dataset.start = start.toFixed(2);
  card.dataset.end = end.toFixed(2);
  card.querySelector('.trim-start').value = trimValue(start);
  card.querySelector('.trim-end').value = trimValue(end);
  card.querySelector('.range-time').textContent = `${mmss(start)} - ${mmss(end)}`;
  card.querySelector('.dur').textContent = `${Math.round(end - start)}s`;
  if (card.querySelector('.captions') && card.querySelector('.captions').open) scheduleCaptionReload();
  updateKept();
  return true;
}

function currentRange(card) {
  return { start: Number(card.dataset.start), end: Number(card.dataset.end) };
}

function trimValue(seconds) {
  seconds = Math.max(0, Number(seconds) || 0);
  return Number.isInteger(seconds) ? mmss(seconds) : `${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(1).padStart(4, '0')}`;
}

const CAPTION_HINTS = {
  none: '',
  pop: 'Big capitals, a few at a time. The word being said lights up.',
  clean: 'White with a dark outline. Easy to read almost anywhere.',
  box: 'White on a dark box, for busy pictures.',
  minimal: 'Small and out of the way.'
};

const POSITION_HINTS = {
  auto: 'Clear of the buttons that TikTok, Reels and Shorts draw over the bottom.',
  top: 'Near the top, clear of the app\'s own header.',
  middle: 'Across the middle of the picture.',
  bottom: 'Low down, still clear of the app\'s buttons on tall clips.'
};

const FRAMING_HINTS = {
  smart: 'The export follows whoever is on screen. Playing here shows roughly where it starts.',
  center: 'Always the middle of the picture.',
  manual: 'Use the slider on the selected clip to pick the spot.',
  fit: 'Nothing is cut off. The gaps are filled with a blurred copy.'
};

function focusOf(card) {
  return [Number(card.dataset.focusX ?? 50), Number(card.dataset.focusY ?? 50)];
}

function previewUrl(clipId, style, focus, start, end) {
  const trim = (start == null || end == null) ? '' : `&start=${start}&end=${end}`;
  return `/clips/${clipJob}/preview?clip=${clipId}&aspect=${encodeURIComponent(aspect)}&framing=${framing}`
    + `&captions=${style}&caption_position=${captionPosition}&caption_offset=${captionOffset}`
    + `&focus_x=${focus[0]}&focus_y=${focus[1]}&edits=${editsVersion}&accent=${captionAccent.slice(1)}${trim}`;
}

function updateCropBoxes() {
  if (!clipJob) return;
  document.querySelectorAll('.clip').forEach(card => {
    const box = card.querySelector('.crop-box');
    if (!box) return;
    if (aspect === 'original' || framing === 'fit') { box.hidden = true; return; }
    const focus = focusOf(card);
    fetch(`/clips/${clipJob}/crop-box?clip=${card.dataset.id}&aspect=${encodeURIComponent(aspect)}`
          + `&framing=${framing}&focus_x=${focus[0]}&focus_y=${focus[1]}`)
      .then(response => response.json())
      .then(data => {
        if (!data.box || !data.source) return;
        const [x, y, w, h] = data.box, [sourceW, sourceH] = data.source;
        box.style.left = (x / sourceW * 100).toFixed(2) + '%';
        box.style.top = (y / sourceH * 100).toFixed(2) + '%';
        box.style.width = (w / sourceW * 100).toFixed(2) + '%';
        box.style.height = (h / sourceH * 100).toFixed(2) + '%';
        box.hidden = false;
        if (card === selectedCard()) {      // where the playing video sits behind the crop
          $('sourceVideo').style.objectPosition = [[x, w, sourceW], [y, h, sourceH]]
            .map(([at, size, full]) => (full > size ? at / (full - size) * 100 : 50).toFixed(1) + '%').join(' ');
        }
        card.querySelector('.focus-y-wrap').hidden = h >= sourceH;
        card.querySelector('.focus-x').value = focus[0];
        card.querySelector('.focus-y').value = focus[1];
      })
      .catch(() => { box.hidden = true; });
  });
}

function scheduleCropBoxes() {
  clearTimeout(cropTimer);
  cropTimer = setTimeout(updateCropBoxes, 200);
}

document.getElementById('aspectChips').addEventListener('click', event => {
  const chip = event.target.closest('.aspect-chip');
  if (!chip) return;
  aspect = chip.dataset.aspect;
  document.querySelectorAll('.aspect-chip').forEach(other => {
    other.setAttribute('aria-pressed', other === chip ? 'true' : 'false');
  });
  $('framingGroup').hidden = aspect === 'original';
  document.querySelectorAll('.clip .focus').forEach(node => { node.hidden = framing !== 'manual' || aspect === 'original'; });
  document.querySelectorAll('.clip .captions[open]').forEach(box => loadCaptions(box.closest('.clip')));
  if (playing) loadLiveCaptions(playing.card);
  refreshStage(0);
  scheduleCropBoxes();
});
$('framingHint').textContent = FRAMING_HINTS.smart;

document.getElementById('framingChips').addEventListener('click', event => {
  const chip = event.target.closest('.framing-chip');
  if (!chip) return;
  framing = chip.dataset.framing;
  document.querySelectorAll('.framing-chip').forEach(other => {
    other.setAttribute('aria-pressed', other === chip ? 'true' : 'false');
  });
  document.getElementById('framingHint').textContent = FRAMING_HINTS[framing];
  document.querySelectorAll('.clip .focus').forEach(node => { node.hidden = framing !== 'manual' || aspect === 'original'; });
  refreshStage(0);
  scheduleCropBoxes();
});

document.getElementById('clipGrid').addEventListener('input', event => {
  if (event.target.classList.contains('focus-x') || event.target.classList.contains('focus-y')) {
    const card = event.target.closest('.clip');
    const focus = focusOf(card);
    if (event.target.classList.contains('focus-x')) focus[0] = Number(event.target.value);
    else focus[1] = Number(event.target.value);
    card.dataset.focusX = focus[0];
    card.dataset.focusY = focus[1];
    scheduleCropBoxes();
    refreshStage();
  }
});

document.getElementById('captionChips').addEventListener('click', event => {
  const chip = event.target.closest('.caption-chip');
  if (!chip) return;
  captionStyle = chip.dataset.style;
  document.querySelectorAll('.caption-chip').forEach(other => {
    other.setAttribute('aria-pressed', other === chip ? 'true' : 'false');
  });
  document.getElementById('captionHint').textContent = CAPTION_HINTS[captionStyle];
  scheduleCaptionReload();
  $('captionExtras').hidden = captionStyle === 'none';
  if (playing) loadLiveCaptions(playing.card);
  refreshStage(0);
});

document.getElementById('captionPosition').addEventListener('click', event => {
  const chip = event.target.closest('.position-chip');
  if (!chip) return;
  captionPosition = chip.dataset.position;
  document.querySelectorAll('.position-chip').forEach(other => {
    other.setAttribute('aria-pressed', other === chip ? 'true' : 'false');
  });
  document.getElementById('offsetControl').hidden = captionPosition === 'auto';
  document.getElementById('captionHint').textContent = POSITION_HINTS[captionPosition];
  if (playing) loadLiveCaptions(playing.card);
  refreshStage(0);
});

document.getElementById('captionOffset').addEventListener('input', event => {
  captionOffset = Math.max(-40, Math.min(40, Number(event.target.value) || 0));
  document.getElementById('offsetValue').textContent = (captionOffset > 0 ? '+' : '') + captionOffset + '%';
  refreshStage();
});

/* ---------- caption editor ---------- */
function captionQuery(card) {
  const range = currentRange(card);
  return `clip=${card.dataset.id}&style=${encodeURIComponent(captionStyle)}`
    + `&aspect=${encodeURIComponent(aspect)}&start=${range.start}&end=${range.end}`;
}

async function loadCaptions(card) {
  if (!clipJob) return;
  const box = card.querySelector('.captions');
  const status = box.querySelector('.cap-save');
  const data = await getJSON(`/clips/${clipJob}/captions?${captionQuery(card)}`);
  if (data.error) { status.textContent = data.error; return; }
  editsVersion = Math.max(editsVersion, Number(data.version) || 0);
  const lines = data.lines || [];
  const edited = lines.filter(line => line.edited).length;
  box.querySelector('.cap-count').textContent = edited ? `(${edited} changed)` : '';
  const holder = box.querySelector('.caption-lines');
  holder.textContent = '';
  if (!lines.length) { status.textContent = 'Nobody speaks in this clip.'; }
  else { status.textContent = edited ? 'Saved' : 'Click a time to hear that line.'; }
  lines.forEach(line => {
    const row = document.createElement('div');
    row.className = 'caption-line' + (line.deleted ? ' deleted' : '') + (line.edited ? ' edited' : '');
    row.dataset.id = line.id;
    row.dataset.sourceStart = line.source_start;
    row.dataset.sourceEnd = line.source_end;
    const chip = document.createElement('button');
    chip.type = 'button'; chip.className = 'cap-time'; chip.textContent = mmss(line.start);
    chip.title = `Jump the player to ${mmss(line.source_start)}`;
    chip.dataset.seek = String(line.source_start);
    const input = document.createElement('input');
    input.className = 'cap-text'; input.type = 'text'; input.value = line.text;
    input.setAttribute('spellcheck', 'true');
    input.dataset.original = line.original;
    input.setAttribute('aria-label', `Caption line starting at ${mmss(line.source_start)} in the source video`);
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'cap-del';
    button.textContent = line.deleted ? 'Restore' : 'Delete';
    button.setAttribute('aria-label', (line.deleted ? 'Restore' : 'Delete') + ' this caption line');
    const dot = document.createElement('span');
    dot.className = 'cap-dot'; dot.hidden = !line.edited;
    dot.setAttribute('aria-label', 'this line was edited');
    row.append(chip, input, button, dot);
    holder.appendChild(row);
  });
}

function scheduleCaptionReload() {
  clearTimeout(captionReloadTimer);
  captionReloadTimer = setTimeout(() => {
    document.querySelectorAll('.clip .captions[open]').forEach(box => loadCaptions(box.closest('.clip')));
  }, 400);
}

function markLineDirty(card, row) {
  const map = dirtyLines.get(card.dataset.id) || new Map();
  map.set(row.dataset.id, { text: row.querySelector('.cap-text').value,
                            deleted: row.classList.contains('deleted') });
  dirtyLines.set(card.dataset.id, map);
  card.querySelector('.cap-save').textContent = 'Saving…';
  clearTimeout(saveTimers.get(card.dataset.id));
  saveTimers.set(card.dataset.id, setTimeout(() => flushCaptions(card), 600));
}

async function flushCaptions(card) {
  const map = dirtyLines.get(card.dataset.id);
  if (!map) return;
  dirtyLines.delete(card.dataset.id);
  const lines = [...map.entries()].map(([id, value]) => ({ id, text: value.text, deleted: value.deleted }));
  const range = currentRange(card);
  const result = await postJSON(`/clips/${clipJob}/captions`,
    { clip: card.dataset.id, style: captionStyle, start: range.start, end: range.end, lines });
  const status = card.querySelector('.cap-save');
  if (result.error) { status.textContent = 'Could not save: ' + result.error; return; }
  editsVersion = Number(result.version) || editsVersion;
  status.textContent = 'Saved';
  loadCaptions(card);
  refreshStage();
}

document.getElementById('clipGrid').addEventListener('toggle', event => {
  const box = event.target.closest('.captions');
  if (box && box.open) loadCaptions(box.closest('.clip'));
}, true);

document.getElementById('clipGrid').addEventListener('input', event => {
  if (event.target.classList.contains('cap-text')) {
    const row = event.target.closest('.caption-line');
    const card = event.target.closest('.clip');
    row.classList.remove('deleted');
    markLineDirty(card, row);
  }
});
document.getElementById('clipGrid').addEventListener('keydown', event => {
  if (event.target.classList.contains('cap-text')) {
    if (event.key === 'Enter') { event.preventDefault(); flushCaptions(event.target.closest('.clip')); }
    if (event.key === 'Escape') { event.target.closest('.captions').open = false; }
  }
});
document.getElementById('clipGrid').addEventListener('click', async event => {
  const chip = event.target.closest('.cap-time');
  if (chip) {
    const card = chip.closest('.clip');
    playClip(card, Number(chip.dataset.seek));
    return;
  }
  if (event.target.classList.contains('cap-del')) {
    const row = event.target.closest('.caption-line');
    const card = row.closest('.clip');
    const input = row.querySelector('.cap-text');
    if (row.classList.contains('deleted')) {
      row.classList.remove('deleted');
      input.value = input.dataset.original;
      input.disabled = false;
      event.target.textContent = 'Delete';
    } else {
      row.classList.add('deleted');
      event.target.textContent = 'Restore';
    }
    markLineDirty(card, row);
    return;
  }
  if (event.target.classList.contains('cap-reset')) {
    const card = event.target.closest('.clip');
    dirtyLines.delete(card.dataset.id);
    const range = currentRange(card);
    const result = await postJSON(`/clips/${clipJob}/captions/reset`,
      { clip: card.dataset.id, start: range.start, end: range.end });
    if (result.error) { card.querySelector('.cap-save').textContent = result.error; return; }
    editsVersion = Number(result.version) || editsVersion;
    card.querySelector('.cap-save').textContent = 'Back to what was heard.';
    loadCaptions(card);
    refreshStage();
  }
});

document.getElementById('fixWord').addEventListener('click', async event => {
  if (event.target.id !== 'fixApply') return;
  const find = document.getElementById('fixFind').value.trim();
  const replace = document.getElementById('fixReplace').value;
  const resultNode = document.getElementById('fixResult');
  if (!find) { resultNode.textContent = 'Type the misheard word first.'; return; }
  busy(event.target, 'Fixing…');
  const result = await postJSON(`/clips/${clipJob}/captions/replace`, { find, replace });
  idle(event.target);
  if (result.error) { resultNode.textContent = result.error; return; }
  editsVersion = Number(result.version) || editsVersion;
  resultNode.textContent = result.replaced ? `${result.replaced} fixed` : '0 found with that spelling';
  document.querySelectorAll('.clip .captions[open]').forEach(box => loadCaptions(box.closest('.clip')));
  refreshStage();
});

async function pollExport(id) {
  const progress = document.getElementById('exportProgress');
  while (true) {
    const state = await getJSON(`/clips/${clipJob}/export/${id}`);
    if (state.state === undefined || (state.error && !state.clips)) { showModal('Export failed', state.error); return null; }
    (state.clips || []).forEach(item => {
      const card = document.querySelector(`.clip[data-id="${item.id}"]`);
      if (!card) return;
      const status = card.querySelector('.cut-status');
      status.hidden = false;
      if (item.status === 'done') {
        status.className = 'cut-status ok';
        status.innerHTML = `<a href="/clips/${clipJob}/export/${id}/file/${item.id}">Download video</a>` +
          (item.srt ? ` · <a href="/clips/${clipJob}/export/${id}/srt/${item.id}">Subtitles</a>` : '');
      } else if (item.status === 'failed') {
        status.className = 'cut-status error';
        status.textContent = 'This one failed: ' + (item.error || 'unknown error');
      } else {
        status.className = 'cut-status';
        status.textContent = 'Exporting…';
      }
    });
    if (state.state !== 'running') {
      const ok = (state.clips || []).filter(item => item.status === 'done').length;
      progress.textContent = state.state === 'done'
        ? `${ok} ready to post`
        : `${ok} of ${(state.clips || []).length} exported. The others say what went wrong.`;
      if (state.zip) {
        const link = document.getElementById('zipLink');
        link.href = `/clips/${clipJob}/export/${id}/zip`;
        link.hidden = false;
      }
      return state;
    }
    progress.textContent = `${state.percent || 0}%`;
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
}

document.getElementById('exportButton').onclick = async () => {
  const cards = [...document.querySelectorAll('.clip')].filter(card => card.querySelector('.keep').checked);
  if (!cards.length) { showModal('Nothing to export', 'Tick Export on the clips you want.'); return; }
  if (!clipJob) { showModal('No clips yet', 'Run a clip search first.'); return; }
  const clips = cards.map(card => ({ id: card.dataset.id, start: Number(card.dataset.start), end: Number(card.dataset.end),
                                     title: card.dataset.title || '', focus_x: focusOf(card)[0], focus_y: focusOf(card)[1] }));
  const button = document.getElementById('exportButton');
  busy(button, 'Exporting…');
  $('exportProgress').textContent = '0%';
  document.getElementById('zipLink').hidden = true;
  const result = await postJSON(`/clips/${clipJob}/export`, { clips, captions: captionStyle,
                                                              srt: document.getElementById('srtToggle').checked,
                                                              aspect: aspect, framing: framing,
                                                              caption_position: captionPosition,
                                                              caption_offset: captionOffset });
  if (result.error) { idle(button); $('exportProgress').textContent = ''; showModal('Export failed', result.error); return; }
  exportId = result.export;
  try { await pollExport(exportId); } finally { idle(button); }
};

async function loadExisting(job) {
  const state = await getJSON('/clips/' + job);
  if (state.state === undefined) {
    rememberJob(null);
    setView('start');
    toast('That run is no longer here');
    return;
  }
  clipJob = job;
  fillForm(state.params);
  await pollClipJob(job, state);
}
function fillForm(params) {
  if (!params) return;
  $('clipCount').value = params.count;
  $('clipMin').value = params.min_len;
  $('clipMax').value = params.max_len;
  $('brief').value = params.brief || '';
  const preset = `${params.min_len}-${params.max_len}`;
  $('clipLength').value = [...$('clipLength').options].some(option => option.value === preset) ? preset : 'custom';
}
const urlJob = new URLSearchParams(location.search).get('job');
if (urlJob) loadExisting(urlJob);

/* Follow a run to its end, however long the video is. */
async function pollClipJob(job, first) {
  let state = first, misses = 0;
  while (true) {
    if (!state) {
      try { state = await getJSON('/clips/' + job); } catch (error) { state = {}; }
    }
    if (clipJob !== job) return null;
    if (state.state === undefined) {      // a dropped connection is not a failed run
      if (++misses > 30) { showModal('Lost contact', state.error || 'The vidoc server is not answering.'); return null; }
    } else {
      misses = 0;
      clipState = state;
      if (state.state !== 'running') break;
      setView('working');
      setStage(state.stage, state.percent);
    }
    await new Promise(resolve => setTimeout(resolve, 1000));
    state = null;
  }
  $('progress').hidden = true;
  $('stats').textContent = '';
  refreshRuns();
  if (state.state === 'failed') {
    noticeFor(state);
    if ((state.clips || []).length) renderClips(state);
    else {
      renderClips({ ...state, clips: [] });
      $('clipGrid').innerHTML = '<p class="stats">Nothing to show yet. Your video is still here, so searching again is quick.</p>';
    }
    if (state.kind === 'auth') offerReconnect(state);
    else showModal('Could not find clips', state.error || 'Something went wrong.');
    return state;
  }
  renderClips(state);
  noticeFor(state);
  return state;
}

async function startClips() {
  const file = $('file').files[0];
  const problem = videoIsUsable(file);
  if (problem) { showModal('Choose a video first', problem); return; }
  const check = checkedSettings(await getJSON('/settings'));
  if (check) { showModal('Check your settings', check); return; }

  const body = new FormData();
  body.append('file', file);
  for (const [key, value] of Object.entries(clipParams())) body.append(key, value);
  body.append('names_terms', $('clipNames').value.trim());

  const button = $('findClips');
  busy(button, 'Uploading…');
  let answer;
  try {
    answer = await uploadForm('/clips', body, percent => { button.textContent = `Uploading ${percent}%`; });
  } catch (error) {
    idle(button);
    showModal('Upload failed', 'The vidoc server did not answer: ' + error.message);
    return;
  }
  idle(button);
  if (!answer.job) { showModal('Could not start', readableError(answer, 0)); return; }
  clipJob = answer.job;
  rememberJob(clipJob);
  $('notice').hidden = true;
  setView('working');
  setStage('queued', 0);
  window.scrollTo(0, 0);
  await pollClipJob(clipJob);
}

async function searchAgain(job, params) {
  busy($('refind'), 'Searching…');
  stopPlaying();
  $('notice').hidden = true;
  const result = await postJSON('/clips/' + job + '/refind', params);
  idle($('refind'));
  if (result.error) { showModal('Could not search again', result.error); return; }
  clipJob = job;
  setView('working');
  setStage('queued', 0);
  window.scrollTo(0, 0);
  await pollClipJob(job);
}

function openSearch(open) {
  $('searchCard').classList.toggle('open', open);
  $('searchToggle').setAttribute('aria-expanded', open ? 'true' : 'false');
}
$('searchToggle').onclick = () => {
  const open = !$('searchCard').classList.contains('open');
  openSearch(open);
  if (open) $('brief').focus();
};
$('ideas').addEventListener('click', event => {
  const idea = event.target.closest('.idea');
  if (idea) $('brief').value = idea.textContent;
});

/* on a phone the look lives in a sheet above the export bar */
function openLook(open) {
  $('lookPanel').classList.toggle('open', open);
  $('lookToggle').setAttribute('aria-expanded', open ? 'true' : 'false');
  if (open) window.scrollTo({ top: document.querySelector('.stage-area').getBoundingClientRect().top + scrollY - 8 });
}
$('lookToggle').onclick = () => openLook(true);
$('lookClose').onclick = () => openLook(false);

document.getElementById('clipForm').addEventListener('submit', event => {
  event.preventDefault();
  startClips();
});
$('refind').onclick = () => {
  if (clipJob) searchAgain(clipJob, { ...clipParams(), names_terms: $('clipNames').value.trim() });
};

refreshRuns();
