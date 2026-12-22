// Beat Uploader page. Sections: helpers · theme and frame · beats · reels · server polling
const $ = id => document.getElementById(id);
const h = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.filter(k => k !== null && k !== undefined));
  return n;
};
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const store = {
  get(k) { try { return JSON.parse(localStorage.getItem(k) || '{}'); } catch (e) { return {}; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
};

const items = [], reels = [];
let mode = 'beats';
const AUDIO_RE = /\.(mp3|wav|flac|aiff?|m4a|ogg)$/i;
const VIDEO_RE = /\.(mp4|mov|m4v|webm|avi)$/i;
const URL_RE = /^https?:\/\/\S+$/i;
const isActive = s => !(s === 'done' || s === 'cancelled' || /^error/.test(s));
const canRetry = it => !!it.jobId && !it.orphan && (/^error/.test(it.status) || it.status === 'cancelled');
const isWaiting = it => /^(waiting|queued|ready to schedule)/.test(it.status);
const isWorking = it => it.jobId && !it.orphan && isActive(it.status) && !isWaiting(it);

// ── Messages: the latest one sits next to the main button, all of them in Activity ──
let serverLog = [];
const clientLines = [];
function updateLog() {
  const box = $('log'), all = serverLog.concat(clientLines);
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
  const text = all.join('\n'), latest = serverLog[serverLog.length - 1] || '';
  if (box.textContent !== text) box.textContent = text;
  if ($('lastLine').textContent !== latest) $('lastLine').textContent = latest;
  if (atBottom) box.scrollTop = box.scrollHeight;
}
function say(text, bad = false) {
  clientLines.push(text);
  if (clientLines.length > 50) clientLines.shift();
  const box = $(mode === 'reels' ? 'rnotice' : 'notice');
  box.textContent = text; box.classList.toggle('bad', bad);
  updateLog();
}
window.addEventListener('error', e => say('Page error: ' + e.message, true));

// ── Dates: <input type=datetime-local> wants local "YYYY-MM-DDTHH:MM" ──
function toLocalInput(d) {
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
const fmtWhen = v => new Date(v).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
const fmtDay = v => new Date(v).toLocaleDateString([], { month: 'short', day: 'numeric' });
const inPast = v => !!v && new Date(v) <= new Date();

// ── Shared settings, remembered between sessions ──
function remember(key, ids, onChange) {
  const saved = store.get(key);
  for (const k of ids) if (k in saved) {
    if ($(k).type === 'checkbox') $(k).checked = !!saved[k]; else $(k).value = saved[k];
  }
  const save = () => store.set(key, Object.assign(store.get(key),
    Object.fromEntries(ids.map(k => [k, $(k).type === 'checkbox' ? $(k).checked : $(k).value]))));
  ids.forEach(k => { $(k).addEventListener('change', save); $(k).addEventListener('input', onChange); });
}

// ═══════════════ Theme and frame ═══════════════
const DEFAULT_SCHEME = 'ember';
const darkMode = matchMedia('(prefers-color-scheme: dark)');
let scheme = store.get('beat-uploader-opts').scheme || '';       // '' = random
if (!PALETTES[scheme]) scheme = '';
let dragging = false;
const rgb = c => `rgb(${c.join(' ')})`;

function buildSchemes() {
  const box = $('schemes');
  const add = (key, name) => {
    const inp = h('input', { type: 'radio', name: 'scheme', value: key, checked: key === scheme, ariaLabel: name });
    inp.onchange = () => {
      scheme = key;
      store.set('beat-uploader-opts', Object.assign(store.get('beat-uploader-opts'), { scheme }));
      updateFrame();
    };
    const lab = h('label', { title: name, className: key ? '' : 'any' }, inp, h('i'));
    if (key) for (const c of ['hi', 'mid', 'lo']) lab.style.setProperty('--' + c, rgb(PALETTES[key].light[c]));
    box.append(lab);
  };
  add('', 'Random');
  for (const [k, p] of Object.entries(PALETTES)) add(k, p.name);
}

function onColor(c) {                                  // black or white text on a fill
  const lum = c.map(v => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  return 1.05 / (lum + 0.05) >= 4.2 ? '#fff' : '#140a08';
}

// The frame shows what's going on the way a video would: name, credit, waveform.
// While a beat renders the page takes that beat's own colours.
function updateFrame() {
  const list = mode === 'beats' ? items : reels, noun = mode === 'beats' ? 'beat' : 'reel';
  const now = list.find(isWorking), sent = list.filter(it => it.jobId);
  const pending = list.filter(it => !it.jobId), queued = sent.filter(it => !it.orphan && isWaiting(it));
  const failed = sent.filter(canRetry), waiting = queued.filter(it => /^waiting/.test(it.status));
  let head, credit = '', facts = '', prompt = '';
  if (dragging) prompt = 'Let go to add';
  if (!list.length) {
    head = `Drop ${noun}s`;
    credit = mode === 'beats' ? 'mp3, wav, flac, aiff, m4a or ogg' : 'Vertical video: mp4, mov, m4v or webm';
  } else if (now) {
    const pct = progressOf(now);
    head = now.title; credit = statusText(now).replace(/ \d+%$/, ''); facts = pct === null ? '' : pct + '%';
    if (!prompt && queued.length) prompt = `${queued.length} more after this`;
  } else if (pending.length) {
    head = `${plural(pending.length, noun)} ready`;
    const dates = pending.map(it => it.publishAt).filter(Boolean).sort();
    const span = dates.length && (fmtDay(dates[0]) === fmtDay(dates[dates.length - 1]) ? fmtDay(dates[0])
      : `${fmtDay(dates[0])} to ${fmtDay(dates[dates.length - 1])}`);
    credit = !dates.length ? `No publish times yet, so ${pending.length === 1 ? 'it goes' : 'they go'} out right away`
      : dates.length === pending.length ? `Publishing ${span}` : `${dates.length} of ${pending.length} scheduled, ${span}`;
  } else if (waiting.length) {
    head = `${plural(waiting.length, 'reel')} waiting`;
    credit = 'Buffer is full. Keep the app open and they go out as slots free up';
  } else if (queued.length) {
    head = 'Starting'; credit = `${plural(queued.length, noun)} queued`;
  } else if (failed.length) {
    head = `${plural(failed.length, noun)} didn't finish`; credit = 'See what happened below, then retry';
  } else {
    head = 'All done'; credit = plural(sent.length, noun);
  }
  const put = (id, t) => { if ($(id).textContent !== t) $(id).textContent = t; };
  put('headline', head); put('credit', credit); put('facts', facts); put('prompt', prompt);
  const tall = !list.length;
  $('frame').classList.toggle('tall', tall);
  $('listHead').hidden = tall;
  put('count', sent.length ? `${sent.filter(it => it.status === 'done').length} of ${list.length} done` : '');
  $('headline').className = head.length > 32 ? 'longer' : head.length > 19 ? 'long' : '';
  $('clearDone').hidden = !sent.some(it => it.orphan || !isActive(it.status));
  $('frameBars').hidden = !now;
  if (now) setBars($('frameBars'), now);

  const pal = PALETTES[(now && now.scheme) || scheme] || PALETTES[DEFAULT_SCHEME];
  const page = darkMode.matches ? pal.dark : pal.light, hot = darkMode.matches || !!now || dragging;
  const inFrame = hot ? pal.dark : pal.light, root = document.documentElement.style;
  const vars = { bg: rgb(page.bg), ink: rgb(page.text), line: rgb(page.line), 'on-line': onColor(page.line),
                 'f-bg': rgb(inFrame.bg), 'f-ink': rgb(inFrame.text), 'f-line': rgb(inFrame.line) };
  for (const [k, v] of Object.entries(vars)) root.setProperty('--' + k, v);
  put('schemeName', scheme ? pal === PALETTES[scheme] ? pal.name : PALETTES[scheme].name : 'random');
  Scene.set({ palette: pal, heat: hot ? 1 : 0, open: now || dragging ? 1 : 0, tall, bars: !!now, wave: now ? now.wave : null,
              progress: now ? (progressOf(now) || 0) / 100 : 0, bpm: now ? parseFloat(now.bpm) || 100 : null });
  updateButtons();
}
darkMode.addEventListener('change', updateFrame);

function updateButtons() {
  const nb = items.filter(it => !it.jobId).length, nr = reels.filter(it => !it.jobId).length;
  const verb = $('skip').checked ? 'Render' : 'Upload', draft = $('rdraft').checked;
  $('start').textContent = nb ? `${verb} ${plural(nb, 'beat')}` : `${verb} beats`;
  $('rstart').textContent = draft ? (nr ? `Save ${plural(nr, 'draft')}` : 'Save drafts') : nr ? `Schedule ${plural(nr, 'reel')}` : 'Schedule reels';
  $('start').disabled = sending || !nb; $('rstart').disabled = sending || !nr;
}
let sending = false;

// ── Status wording ──
const progressOf = it => { const m = it.status.match(/ (\d+)%$/); return m ? +m[1] : null; };
function statusText(it) {
  const s = it.status;
  if (/^error/.test(s)) return it.jobId ? 'Failed' : 'Not sent';
  const known = { 'BeatStars upload': 'Uploading to BeatStars', 'Buffer processing': 'Buffer is processing it', queued: 'Queued',
                  'ready — Buffer full': 'Not sent, Buffer is full', 'waiting — behind an earlier reel': 'Waiting behind an earlier reel' };
  if (known[s]) return known[s];
  if (/^waiting for Buffer slot/.test(s)) return 'Waiting for a slot on ' + s.split(': ')[1];
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function fillStatus(it) {
  const box = it.statusBox;
  if (!box) return;
  const cls = 'status' + (/^error/.test(it.status) ? ' bad' : it.status === 'done' ? ' done' : isWorking(it) ? ' busy' : '');
  if (box.className !== cls) box.className = cls;
  if (it.status === 'done' && /^http/.test(it.url || '')) {
    const t = it.publishAt && !inPast(it.publishAt) ? 'Scheduled on YouTube' : 'Watch on YouTube';
    if (box.textContent !== t) box.replaceChildren(h('a', { href: it.url, target: '_blank', rel: 'noopener', textContent: t }));
  } else {
    let t = statusText(it);
    if (it.status === 'done' && it.url)
      t = /^draft: /.test(it.url) ? 'Drafts saved: ' + it.url.slice(7).replaceAll(' · ', ', ')
        : it.trialDelay !== undefined ? 'Scheduled on ' + it.url.replaceAll(' · ', ', ') : 'Saved as ' + it.url;
    if (box.textContent !== t) box.textContent = t;
  }
  if (it.bars) setBars(it.bars, it);
}

// ── Waveform bars (same maths as the video's progress bar) ──
let decoding = Promise.resolve();
function readWave(it) {
  decoding = decoding.then(async () => {
    if (!items.includes(it)) return;
    const ctx = new OfflineAudioContext(1, 1, 22050);
    const a = await ctx.decodeAudioData(await it.file.arrayBuffer());
    const y = a.getChannelData(0), n = 320, step = y.length / n, rms = [];
    for (let k = 0; k < n; k++) {
      let s = 0; const from = Math.floor(k * step), to = Math.floor((k + 1) * step);
      for (let i = from; i < to; i++) s += y[i] * y[i];
      rms.push(Math.sqrt(s / Math.max(1, to - from)));
    }
    const top = rms.slice().sort((p, q) => p - q)[Math.floor(n * 0.97)] || 1;
    it.wave = rms.map(v => Math.min(1, v / top) ** 0.9);
    const path = it.wave.map((v, k) => { const b = Math.max(0.04, v); return `M${k + 0.19} 1V${(1 - b).toFixed(3)}h.62V1z`; }).join('');
    it.waveMask = `url("data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${n} 1" preserveAspectRatio="none"><path d="${path}"/></svg>`)}")`;
    fillStatus(it); updateFrame();
  }).catch(() => {});                                  // e.g. AIFF: the browser can't read it, the renderer can
}
function setBars(el, it) {
  const p = it.status === 'done' ? 100 : progressOf(it);
  const mask = it.waveMask || 'none';
  if (el.dataset.mask !== String(!!it.waveMask) + it.name) {
    el.dataset.mask = String(!!it.waveMask) + it.name;
    el.style.setProperty('--wave', mask); el.classList.toggle('flat', !it.waveMask);
  }
  el.style.setProperty('--p', (p || 0) + '%');
  if (el.id !== 'frameBars') el.hidden = !it.waveMask && p === null;
}

// ── Building blocks for rows ──
const cross = () => { const b = h('span'); b.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M1.5 1.5l9 9M10.5 1.5l-9 9"/></svg>'; return b.firstChild; };

let fieldId = 0;
// A labelled field. get(): what to show · set(v): typed value · reset: {on(), text, run()} drops an override · note(): {text, bad}
function field(it, label, input, { cls = 's3', get, set, reset, note, hide } = {}) {
  const extra = h('span'), noteEl = h('span', { className: 'n' });
  let btn = null;
  if (note) extra.append(noteEl);
  if (reset) {
    btn = h('button', { type: 'button', className: 'text', textContent: reset.text });
    btn.onclick = e => { e.preventDefault(); reset.run(); input.blur(); it.sync(); };
    extra.append(btn);
  }
  // <label for>, not a wrapping label: a click on the name must never hit the reset button
  input.id = 'f' + (++fieldId);
  const box = h('div', { className: 'f ' + cls }, h('div', { className: 'lab' }, h('label', { textContent: label, htmlFor: input.id }), extra), input);
  input.addEventListener('input', () => { set(input.value); it.sync(); });
  it.fields.push(() => {
    if (hide) box.hidden = hide();
    const v = get() || '';
    if (document.activeElement !== input && input.value !== v) input.value = v;
    if (btn) btn.hidden = !reset.on();
    if (note) { const n = note(); noteEl.textContent = n.text; noteEl.classList.toggle('bad', !!n.bad); input.classList.toggle('bad', !!n.bad); }
  });
  return box;
}

function rowShell(it, list, noun, rerender) {
  it.fields = [];
  const locked = !!it.jobId;
  it.statusBox = h('div', { className: 'status' });
  const top = h('div', { className: 'rowTop' });
  if (locked) top.append(h('h4', { className: 'name', textContent: it.title, title: it.name }), it.statusBox);
  else {
    const name = h('input', { className: 'name', value: it.title, placeholder: `${noun} name`, ariaLabel: `${noun} name`, title: it.name });
    name.oninput = () => { it.title = name.value; it.sync(); };
    const x = h('button', { className: 'x', ariaLabel: `Remove ${it.title}`, title: 'Remove' }, cross());
    x.onclick = () => { list.splice(list.indexOf(it), 1); rerender(); };
    top.append(name, it.statusBox, x);
  }
  if (canRetry(it)) {
    const b = h('button', { textContent: 'Retry', title: noun === 'Beat' ? 'Skips the render if it already finished' : 'Only the platforms that failed' });
    b.onclick = () => retry(it, rerender);
    top.append(b);
  }
  it.notesBox = h('ul', { className: 'notes' });
  return { top, locked };
}
function setNotes(it, notes) {
  if (/^error/.test(it.status)) notes = [{ text: it.status.replace(/^error: ?/, ''), kind: 'bad' }, ...notes];
  const key = JSON.stringify(notes);
  if (it.notesKey === key && it.notesBox.childElementCount === notes.length) return;
  it.notesKey = key;
  it.notesBox.replaceChildren(...notes.map(n => h('li', { className: n.kind || '', textContent: n.text })));
}
const metaLine = parts => h('div', { className: 'meta' }, ...parts.filter(Boolean).map(t => h('span', { textContent: t })));

// Rebuilds only the rows whose shape changed, so typing in one row survives updates to another
function syncList(ul, list, build) {
  const nodes = new Set(list.map(it => it.node));
  [...ul.children].forEach(n => { if (!nodes.has(n)) n.remove(); });
  list.forEach((it, i) => {
    const key = [it.jobId, canRetry(it), it.orphan].join();
    if (it.key !== key) {
      const n = build(it);
      if (it.node) it.node.replaceWith(n);
      it.node = n; it.key = key;
    }
    if (ul.children[i] !== it.node) ul.insertBefore(it.node, ul.children[i] || null);
    it.sync();
  });
  updateFrame();
}

// ═══════════════ Beats ═══════════════
const OPT_IDS = ['tags', 'privacy', 'defBeatstars', 'schedEvery', 'bsUpload', 'deleteRender', 'prompts', 'skip'];

// Beat files are named "<name> <bpm> <producer>", e.g. "NightDrive 140 pk.mp3".
// The bpm token anchors the split: everything before is the beat name,
// everything after is the producer(s). Falls back to the whole stem as title.
function parseBeatFilename(filename) {
  const stem = filename.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
  const tokens = stem.split(/\s+/);
  let bpmIdx = -1, bpm = null;
  for (let i = 1; i < tokens.length; i++) {   // bpm is never the first token
    const m = tokens[i].match(/^(\d{2,3})(bpm)?$/i);
    if (m && +m[1] >= 40 && +m[1] <= 300) { bpmIdx = i; bpm = m[1]; }
  }
  if (bpmIdx < 0) return { title: stem, bpm: null, producer: null };
  return {
    title: tokens.slice(0, bpmIdx).join(' ') || stem,
    bpm: bpm,
    // filenames already carry the credit ("... 140 prod pk"): strip it,
    // the title/overlay templates add their own "prod"
    producer: tokens.slice(bpmIdx + 1).join(' ').replace(/^prod\.?\s+/i, '') || null,
  };
}

// Mirrors utils.format_youtube_title (keep the two in sync)
function formatYtTitle(title, bpm, producer, tags) {
  const clean = s => (s || '').replace(/[<>]/g, '').trim();
  title = clean(title);
  const bpmNum = clean(bpm).toLowerCase().replace('bpm', '').trim() || 'auto';
  const prods = clean(producer).split(',')
    .map(p => clean(p).replace(/^prod\.?\s+/i, '')).filter(Boolean);
  const prodPart = prods.length <= 1 ? (prods[0] || '')
    : prods.slice(0, -1).join(', ') + ' and ' + prods[prods.length - 1];
  const tagPart = clean(tags).split(',').map(clean).filter(Boolean).join(' x ');
  const candidates = [
    `[Free] ${tagPart ? tagPart + ' ' : ''}type beat - "${title}" ${bpmNum} bpm, prod ${prodPart}`,
    `[Free] type beat - "${title}" ${bpmNum} bpm, prod ${prodPart}`,
    `[Free] type beat - "${title}" ${bpmNum} bpm`,
  ];
  for (const c of candidates) if (c.length <= 100) return c;
  return candidates[2].slice(0, 100);
}

// Per-beat values follow the shared ones until edited (null = follow)
const effTags = it => it.tags !== null ? it.tags : $('tags').value;
const autoTitle = it => formatYtTitle(it.title, it.bpm, it.producer || 'pk', effTags(it));
const effTitle = it => it.ytTitle !== null ? it.ytTitle : autoTitle(it);
const badTitle = t => !t.trim() || t.length > 100 || /[<>]/.test(t);
const titleNote = t => ({ text: `${t.length}/100`, bad: badTitle(t) });
const bsUploads = () => $('bsUpload').checked && !$('skip').checked;

function addFiles(files) {
  for (const f of files) {
    if (items.some(it => it.name === f.name && !it.jobId)) continue;
    const it = Object.assign(parseBeatFilename(f.name), {
      file: f, name: f.name, beatstars: '', publishAt: '',
      tags: null, ytTitle: null,
      jobId: null, status: 'ready', url: null,
    });
    items.push(it);
    readWave(it);
  }
  render();
}

function itemFromServer(jid, j) {
  return {
    file: null, name: j.filename, title: j.title, bpm: j.bpm, producer: j.producer,
    beatstars: j.beatstars_url || '', bsUpload: j.bs_upload, skip: j.skip_youtube, scheme: j.scheme,
    publishAt: j.publish_at ? toLocalInput(new Date(j.publish_at)) : '',
    tags: (j.tags || []).join(', '), ytTitle: j.yt_title || null,
    jobId: jid, status: j.status, url: j.url,
  };
}

function beatProblems(it) {
  const p = [], skip = $('skip').checked, shared = bsUploads() ? '' : $('defBeatstars').value.trim();
  if (it.beatstars && !URL_RE.test(it.beatstars)) p.push("The BeatStars link isn't a web address");
  else if (!it.beatstars && shared && !URL_RE.test(shared)) p.push("The shared BeatStars link isn't a web address");
  if (!skip && badTitle(effTitle(it))) p.push('The YouTube title needs 1 to 100 characters, without < or >');
  if (!skip && inPast(it.publishAt)) p.push('The publish time is in the past');
  return p;
}

function buildBeat(it) {
  const { top, locked } = rowShell(it, items, 'Beat', render);
  it.bars = h('div', { className: 'bars' });
  const body = h('div', { className: 'body' }, top, it.bars);
  if (locked) {
    body.append(metaLine([
      it.skip ? null : effTitle(it),
      it.publishAt && !it.skip ? 'Publishes ' + fmtWhen(it.publishAt) : null,
      it.beatstars ? it.beatstars.replace(/^https?:\/\//, '') : it.bsUpload ? 'Also goes on BeatStars' : null]));
  } else {
    const link = h('input', { type: 'url', spellcheck: false });
    // Pasting several links fills this beat and the ones below it, in order
    link.onpaste = e => {
      const urls = (e.clipboardData.getData('text') || '').split(/\s+/).filter(s => URL_RE.test(s));
      if (urls.length < 2) return;
      e.preventDefault();
      const targets = items.slice(items.indexOf(it)).filter(x => !x.jobId);
      targets.forEach((x, k) => { if (k < urls.length) x.beatstars = urls[k]; });
      const extra = urls.length - targets.length;
      say(`Filled in ${plural(Math.min(urls.length, targets.length), 'BeatStars link')}, top to bottom` + (extra > 0 ? `. ${extra} left over` : ''));
      link.blur(); render();
    };
    it.fields.push(() => { link.placeholder = bsUploads() ? 'Added after upload' : $('defBeatstars').value.trim() || 'https://beatstars.com/…'; });
    body.append(h('div', { className: 'fields' },
      field(it, 'BPM', h('input', { placeholder: 'Auto', inputMode: 'numeric', title: 'Leave empty to detect it' }), { cls: 's1', get: () => it.bpm, set: v => { it.bpm = v; } }),
      field(it, 'Producers', h('input', { placeholder: 'pk', title: 'Separate co-producers with commas: pk, frankii' }),
        { cls: 's2', get: () => it.producer, set: v => { it.producer = v; } }),
      field(it, 'Publish', h('input', { type: 'datetime-local', title: 'Uploads as private, then YouTube publishes it at this time' }),
        { get: () => it.publishAt, set: v => { it.publishAt = v; }, note: () => ({ text: it.publishAt ? '' : 'Empty: right away', bad: !$('skip').checked && inPast(it.publishAt) }) }),
      field(it, 'Tags', h('input'), { get: () => effTags(it), set: v => { it.tags = v; },
        reset: { text: 'Use shared', on: () => it.tags !== null, run: () => { it.tags = null; } } }),
      field(it, 'BeatStars link', link, { get: () => it.beatstars, set: v => { it.beatstars = v.trim(); },
        note: () => ({ text: '', bad: !!it.beatstars && !URL_RE.test(it.beatstars) }) }),
      field(it, 'YouTube title', h('input'), { cls: 'full', get: () => effTitle(it), set: v => { it.ytTitle = v; }, note: () => titleNote(effTitle(it)),
        reset: { text: 'Write it for me', on: () => it.ytTitle !== null, run: () => { it.ytTitle = null; } } })));
  }
  body.append(it.notesBox);
  it.sync = () => {
    it.fields.forEach(f => f());
    fillStatus(it);
    const notes = locked ? [] : beatProblems(it).map(text => ({ text, kind: 'bad' }));
    if (!locked && !notes.length && !it.beatstars && !bsUploads() && !$('defBeatstars').value.trim() && !$('skip').checked)
      notes.push({ text: 'No BeatStars link for the description', kind: 'warn' });
    setNotes(it, notes);
  };
  return h('li', { className: 'row' + (locked ? ' locked' : '') }, body);
}
const render = () => syncList($('queue'), items, buildBeat);

const syncBeats = () => {
  $('defLinkField').hidden = $('bsUpload').checked || $('skip').checked;      // only used when beats aren't sent to BeatStars
  items.forEach(it => it.sync && it.sync());
  updateFrame();
};

// Every N calendar days (keeps the hour across DST) or hours
function spread(list, start, every, unit) {
  list.forEach((it, k) => {
    const d = new Date(start);
    if (unit === 'hours') d.setHours(d.getHours() + k * every); else d.setDate(d.getDate() + k * every);
    it.publishAt = toLocalInput(d);
  });
}
function applySchedule() {
  const targets = items.filter(it => !it.jobId);
  if (!targets.length) return say('Add beats first, then apply the schedule', true);
  const start = $('schedStart').value;
  if (!start) {
    targets.forEach(it => { it.publishAt = ''; });
    say('Publish times cleared. Beats go public as soon as they upload');
  } else {
    const every = Math.max(0, Math.round(+$('schedEvery').value || 0));
    spread(targets, start, every, 'days');
    say(`${plural(targets.length, 'beat')} scheduled from ${fmtWhen(start)}` + (targets.length > 1 ? `, ${plural(every, 'day')} apart` : ''));
  }
  render();
}
$('schedApply').onclick = applySchedule;

$('schedAfter').onclick = async () => {
  if (!items.some(it => !it.jobId)) return say('Add beats first, then schedule them', true);
  const btn = $('schedAfter');
  btn.disabled = true;
  say('Looking up your last scheduled video. The first time, Google asks you to allow it');
  try {
    const r = await (await fetch('/api/last_scheduled')).json();
    if (!r.last) return say(r.error || 'Nothing is scheduled yet. Pick a first date, then Apply', !!r.error);
    const every = Math.max(1, Math.round(+$('schedEvery').value || 1));
    const d = new Date(r.last);
    d.setDate(d.getDate() + every);            // same time of day, N days later
    $('schedStart').value = toLocalInput(d);
    applySchedule();
    say(`Your last one is ${fmtWhen(r.last)} (${r.source === 'queue' ? 'queued here' : 'on YouTube'}), so these start ${fmtWhen(d)}` + (r.error ? '. ' + r.error : ''));
  } catch (e) {
    say("Couldn't look up the schedule: " + e.message, true);
  } finally {
    btn.disabled = false;
  }
};

// Sends one queue entry's file; a failure stays on its row, ready to send again
async function send(it, url, params, rerender, onQueued) {
  it.status = 'sending'; rerender();
  try {
    const resp = await fetch(url + '?' + new URLSearchParams(params), { method: 'POST', body: it.file });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || 'server said ' + resp.status);
    onQueued && onQueued();
    it.jobId = data.id;
    it.status = 'queued';
  } catch (e) {
    it.status = 'error: ' + e.message;
    say(`"${it.title}" wasn't sent: ${e.message}`, true);
  }
  rerender();
}
function blockedBy(list, problems) {
  const bad = list.filter(it => problems(it).length);
  if (!bad.length) return false;
  say(`Fix ${plural(bad.length, mode === 'beats' ? 'beat' : 'reel')} first: ${bad.map(it => `"${it.title}"`).join(', ')}`, true);
  bad[0].node.scrollIntoView({ block: 'center' });
  return true;
}

$('start').onclick = async () => {
  const pending = items.filter(it => !it.jobId);
  if (!pending.length || blockedBy(pending, beatProblems)) return;
  const skip = $('skip').checked, bsUp = bsUploads(), defLink = $('defBeatstars').value.trim();
  sending = true;
  try {
    for (const it of pending) {
      await send(it, '/api/submit', {
        filename: it.name,
        title: it.title,
        bpm: it.bpm || '',
        producer: it.producer || '',
        tags: effTags(it),
        yt_title: it.ytTitle !== null ? it.ytTitle.trim() : '',
        beatstars: it.beatstars || (bsUp ? '' : defLink),
        bs: bsUp ? '1' : '',
        privacy: $('privacy').value,
        publish_at: !skip && it.publishAt ? new Date(it.publishAt).toISOString() : '',
        scheme,
        skip: skip ? '1' : '',
        del: $('deleteRender').checked ? '1' : '',
        prompts: $('prompts').checked ? '1' : '0',
      }, render, () => {
        it.tags = effTags(it); it.skip = skip; it.bsUpload = bsUp && !it.beatstars;
        it.beatstars = it.beatstars || (bsUp ? '' : defLink);
      });
    }
    if (pending.every(it => it.jobId)) say('All queued. You can close this tab, the app keeps working and quits when it\'s done');
  } finally {
    sending = false; render();
  }
};

async function retry(it, rerender) {
  const resp = await fetch('/api/retry?id=' + it.jobId, { method: 'POST' }).catch(() => null);
  if (resp && resp.ok) { it.status = 'queued'; rerender(); }
  else say(`Couldn't retry "${it.title}"`, true);
}

$('bsConnect').onclick = async () => {
  await fetch('/api/beatstars/login', { method: 'POST' }).catch(() => {});
  say('Log in to BeatStars in the Chrome window. It closes itself once you\'re connected');
};

// ═══════════════ Reels (Buffer → Instagram, TikTok, Shorts) ═══════════════
const SERVICES = ['instagram', 'tiktok', 'youtube'];
const SVC_NAME = { instagram: 'Instagram', tiktok: 'TikTok', youtube: 'YouTube' };
const chanSel = { instagram: $('chInstagram'), tiktok: $('chTiktok'), youtube: $('chYoutube') };
const slotBox = { instagram: $('slInstagram'), tiktok: $('slTiktok'), youtube: $('slYoutube') };
const IG_LABEL = { reel: 'Reel', trial_auto: 'Trial, auto-share', trial_manual: 'Trial, manual share',
                   both_manual: 'Reel + trial, manual', both_auto: 'Reel + trial, auto' };
const IG_USER_RE = /^[A-Za-z0-9._]{1,30}$/;
const parseCollabs = s => (s || '').split(/[\s,]+/).map(c => c.replace(/^@+/, '')).filter(Boolean);
const R_OPT_IDS = ['rcaption', 'rcta', 'rctaAll', 'rigMode', 'rtrialDelay', 'rschedEvery', 'rschedUnit', 'rytPrivacy', 'rdraft', 'rwhenFull'];
let channelsLoaded = false;

const activeChannels = () => Object.fromEntries(SERVICES.filter(s => chanSel[s].value).map(s => [s, chanSel[s].value]));
const saveChannels = () => store.set('beat-uploader-channels', Object.fromEntries(SERVICES.map(s => [s, chanSel[s].value])));
SERVICES.forEach(s => chanSel[s].addEventListener('change', () => { saveChannels(); syncReels(); }));

async function loadChannels(refresh) {
  SERVICES.forEach(s => { chanSel[s].replaceChildren(new Option('Loading…', '')); });
  let r;
  try { r = await (await fetch('/api/buffer/channels' + (refresh ? '?refresh=1' : ''))).json(); }
  catch (e) { r = { channels: [], error: e.message }; }
  const saved = store.get('beat-uploader-channels');
  for (const s of SERVICES) {
    const sel = chanSel[s], mine = (r.channels || []).filter(c => c.service === s);
    sel.replaceChildren(new Option(mine.length ? 'Off' : r.error ? "Buffer isn't connected" : 'Not connected in Buffer', ''));
    for (const c of mine) sel.add(new Option((c.displayName || c.name) + (c.isQueuePaused ? ' (queue paused)' : ''), c.id));
    const first = mine[0] ? mine[0].id : '';
    sel.value = s in saved ? saved[s] : first;          // '' saved = you turned it off
    if (saved[s] && sel.value !== saved[s]) sel.value = first;   // saved channel is gone
  }
  if (r.error) say('Buffer: ' + r.error, true);
  else {
    channelsLoaded = true;
    loadCapacity();
    if (!(r.channels || []).length) say('Buffer has no Instagram, TikTok or YouTube channels yet. Connect them in Buffer, then refresh', true);
    else if (refresh) say('Channels and slots are up to date');
  }
  syncReels();
}
$('rreload').onclick = () => loadChannels(true);

// ── Buffer's scheduled-post limit (per channel) ──
let capacity = null, capacityError = '';
// Buffer posts a reel needs per channel id (reel + trial copy = 2 on Instagram)
function needsFor(it, chans) {
  const n = {};
  for (const [s, id] of Object.entries(chans))
    n[id] = (n[id] || 0) + (s === 'instagram' && effIg(it).startsWith('both') ? 2 : 1);
  return n;
}
// Free slots per channel id = limit − scheduled in Buffer − still to send from this app
function freeSlots(cap) {
  const free = {};
  for (const id of Object.values(activeChannels())) {
    const c = cap.channels[id] || { scheduled: 0 };
    free[id] = cap.limit - c.scheduled - (cap.pending[id] || 0);
  }
  return free;
}
const byTime = (a, b) => (a.publishAt || '').localeCompare(b.publishAt || '');
// Reels (in publish order) that fit on EVERY selected platform; stops at the
// first one that doesn't, so nothing jumps the queue.
function reelsThatFit(list, chans, free) {
  free = Object.assign({}, free);
  const out = [];
  for (const it of list.slice().sort(byTime)) {
    const need = needsFor(it, chans);
    if (Object.entries(need).some(([id, n]) => (free[id] || 0) < n)) break;
    Object.entries(need).forEach(([id, n]) => { free[id] -= n; });
    out.push(it);
  }
  return out;
}
async function fetchCapacity() {
  const r = await (await fetch('/api/buffer/capacity')).json();
  if (r.error) throw new Error(r.error);
  capacity = r; capacityError = '';
}
async function loadCapacity() {
  try { await fetchCapacity(); } catch (e) { capacityError = "Couldn't read Buffer's slots: " + e.message; }
  showCapacity();
}
function showCapacity() {
  const chans = activeChannels(), waiting = reels.filter(it => !it.jobId), draft = $('rdraft').checked;
  for (const s of SERVICES) slotBox[s].replaceChildren();
  $('rcap').textContent = capacityError;
  if (!capacity) return;
  const free = freeSlots(capacity), need = {};
  if (!draft) waiting.forEach(it => Object.entries(needsFor(it, chans)).forEach(([id, n]) => { need[id] = (need[id] || 0) + n; }));
  for (const [s, id] of Object.entries(chans)) {
    const f = Math.max(0, free[id]), used = capacity.limit - f, add = Math.min(f, need[id] || 0), next = (capacity.channels[id] || {}).next;
    const box = slotBox[s];
    if (capacity.limit <= 20)
      box.append(h('span', { className: 'seg', ariaHidden: 'true' }, ...Array.from({ length: capacity.limit }, (_, i) =>
        h('i', { className: i < used ? 'used' : i < used + add ? 'new' : '' }))));
    box.append(f <= 0 && next ? `Full until ${fmtWhen(next)}` : `${f} of ${capacity.limit} free`);
    box.classList.toggle('short', (need[id] || 0) > f || f <= 0);
  }
  const fits = reelsThatFit(waiting, chans, free).length, over = waiting.length - fits;
  if (!draft && over > 0 && Object.keys(chans).length)
    $('rcap').textContent = `Buffer has room for ${fits} of these ${waiting.length} on every platform. `
      + ($('rwhenFull').value === 'stop' ? `The other ${over} won't be sent.` : `The other ${over} will wait here, so keep the app open.`);
}

// Per-reel values follow the shared defaults until edited (null = follow)
const effCaption = it => it.caption !== null ? it.caption : $('rcaption').value.split('{name}').join(it.title);
const effIg = it => it.igMode !== null ? it.igMode : $('rigMode').value;
const effYt = it => it.ytTitle !== null ? it.ytTitle : it.title;
const ctaFor = it => it.keyword.trim() ? $('rcta').value.split('{keyword}').join(it.keyword.trim()) : '';
const trialDelay = () => Math.max(0, Math.round(+$('rtrialDelay').value || 0));
// Mirrors gui._reel_text (keep the two in sync)
function reelText(it, service) {
  const caption = effCaption(it).trim(), cta = ctaFor(it).trim();
  if (cta && (service === 'instagram' || $('rctaAll').checked)) return caption ? caption + '\n\n' + cta : cta;
  return caption;
}
const hashtagCount = t => (t.match(/#/g) || []).length;

function reelProblems(it) {
  const p = [], chans = activeChannels();
  for (const s of Object.keys(chans)) {
    const t = reelText(it, s);
    if (s !== 'youtube' && t.length > 2200) p.push(`The ${SVC_NAME[s]} caption is over 2200 characters`);
    if (s === 'instagram' && hashtagCount(t) > 30) p.push('Instagram allows at most 30 hashtags');
    if (s === 'youtube' && /[<>]/.test(t)) p.push("YouTube descriptions can't contain < or >");
  }
  if (chans.youtube && badTitle(effYt(it))) p.push('The YouTube title needs 1 to 100 characters, without < or >');
  const collabs = chans.instagram ? parseCollabs(it.collabs) : [];
  if (collabs.length > 5) p.push('Instagram allows at most 5 collaborators');
  const badUser = collabs.find(c => !IG_USER_RE.test(c));
  if (badUser) p.push(`"${badUser}" isn't an Instagram username`);
  if (collabs.length && effIg(it).startsWith('trial'))
    p.push("Trial reels can't have collaborators. Post as a reel and trial copy instead, and they go on the reel");
  if (inPast(it.publishAt)) p.push('The publish time is in the past');
  return p;
}

function readPoster(it) {                              // a still from the video, to tell reels apart
  it.poster = h('canvas', { className: 'poster', width: 144, height: 256 });
  const v = h('video', { muted: true, playsInline: true, preload: 'auto', src: URL.createObjectURL(it.file) });
  const done = () => URL.revokeObjectURL(v.src);
  v.onloadedmetadata = () => { v.currentTime = Math.min(1, v.duration / 3 || 0); };
  v.onseeked = () => {
    const c = it.poster, k = Math.max(c.width / v.videoWidth, c.height / v.videoHeight), w = v.videoWidth * k, hh = v.videoHeight * k;
    c.getContext('2d').drawImage(v, (c.width - w) / 2, (c.height - hh) / 2, w, hh);
    done();
  };
  v.onerror = done;
}
function addReels(files) {
  for (const f of files) {
    if (reels.some(it => it.name === f.name && !it.jobId)) continue;
    const it = {
      file: f, name: f.name,
      title: f.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim(),
      caption: null, igMode: null, ytTitle: null,
      keyword: '', collabs: '', publishAt: '', trialDelay: 0,
      jobId: null, status: 'ready', url: null,
    };
    reels.push(it);
    readPoster(it);
  }
  renderReels();
}

function reelFromServer(jid, j) {
  return {
    file: null, name: j.filename, title: j.title,
    caption: j.caption || '', igMode: j.ig_mode, ytTitle: j.yt_title || null,
    keyword: j.keyword || '', channels: j.channels || {}, draft: j.draft,
    collabs: (j.collabs || []).map(c => '@' + c).join(', '), trialDelay: j.trial_delay || 0,
    publishAt: j.publish_at ? toLocalInput(new Date(j.publish_at)) : '',
    jobId: jid, status: j.status, url: j.url,
  };
}

function buildReel(it) {
  const { top, locked } = rowShell(it, reels, 'Reel', renderReels);
  const body = h('div', { className: 'body' }, top);
  if (locked) {
    it.bars = h('div', { className: 'bars flat' });
    const ch = it.channels || {}, collabs = parseCollabs(it.collabs);
    body.append(it.bars, metaLine([
      it.draft ? 'Draft' : it.publishAt ? fmtWhen(it.publishAt) : 'Right after upload',
      Object.keys(ch).map(s => SVC_NAME[s]).join(', '),
      ch.instagram && it.igMode !== 'reel' ? IG_LABEL[it.igMode] + (it.trialDelay && it.igMode.startsWith('both') ? ` (${it.trialDelay} h later)` : '') : null,
      ch.instagram && collabs.length ? 'With ' + collabs.map(c => '@' + c).join(', ') : null,
      it.keyword.trim() ? `Keyword ${it.keyword.trim()}` : null]));
  } else {
    const ig = h('select');
    for (const [v, t] of Object.entries(IG_LABEL)) ig.add(new Option(t, v));
    const noIg = () => !chanSel.instagram.value;
    body.append(h('div', { className: 'fields' },
      field(it, 'Caption', h('textarea', { rows: 3, placeholder: 'Caption and hashtags' }), { cls: 'cap', get: () => effCaption(it), set: v => { it.caption = v; },
        note: () => { const t = reelText(it, 'instagram'), n = hashtagCount(t);
                      return { text: `${t.length}/2200` + (n ? `, ${plural(n, 'hashtag')}` : ''), bad: t.length > 2200 || n > 30 }; },
        reset: { text: 'Use shared', on: () => it.caption !== null, run: () => { it.caption = null; } } }),
      field(it, 'Publish', h('input', { type: 'datetime-local' }), { get: () => it.publishAt, set: v => { it.publishAt = v; },
        note: () => ({ text: it.publishAt ? '' : 'Empty: right away', bad: inPast(it.publishAt) }) }),
      field(it, 'ManyChat keyword', h('input', { placeholder: 'BEAT', title: 'Adds your "comment this word" line to the caption' }),
        { get: () => it.keyword, set: v => { it.keyword = v; kwSummary(); } }),
      field(it, 'Instagram post', ig, { cls: 's3', get: () => effIg(it), set: v => { it.igMode = v; showCapacity(); }, hide: noIg,
        reset: { text: 'Use shared', on: () => it.igMode !== null, run: () => { it.igMode = null; showCapacity(); } } }),
      field(it, 'Instagram collaborators', h('input', { placeholder: '@name, @name', spellcheck: false, title: 'Up to 5. They accept the invite in the app. For plain mentions, type @name in the caption' }),
        { get: () => it.collabs, set: v => { it.collabs = v; }, hide: noIg }),
      field(it, 'YouTube title', h('input'), { cls: 'full', get: () => effYt(it), set: v => { it.ytTitle = v; }, note: () => titleNote(effYt(it)),
        hide: () => !chanSel.youtube.value,
        reset: { text: 'Use the reel name', on: () => it.ytTitle !== null, run: () => { it.ytTitle = null; } } })));
  }
  body.append(it.notesBox);
  it.sync = () => {
    it.fields.forEach(f => f());
    fillStatus(it);
    const notes = locked ? [] : reelProblems(it).map(text => ({ text, kind: 'bad' }));
    if (!locked && ctaFor(it).trim()) notes.push({ text: `Added to the ${$('rctaAll').checked ? 'caption everywhere' : 'Instagram caption'}: ${ctaFor(it).trim()}` });
    setNotes(it, notes);
  };
  return h('li', { className: 'row' + (locked ? ' locked' : '') }, it.poster || null, body);
}
const renderReels = () => { syncList($('rqueue'), reels, buildReel); kwSummary(); showCapacity(); };
const syncReels = () => {
  $('trialDelayField').hidden = !$('rigMode').value.startsWith('both') && !reels.some(it => !it.jobId && effIg(it).startsWith('both'));
  reels.forEach(it => it.sync && it.sync());
  kwSummary(); showCapacity(); updateFrame();
};
function kwSummary() {
  const kws = [...new Set(reels.filter(it => !it.jobId && it.keyword.trim()).map(it => it.keyword.trim()))];
  $('rkwSummary').textContent = kws.length ? `Keywords in this batch: ${kws.join(', ')}` : '';
}

$('rschedApply').onclick = () => {
  const targets = reels.filter(it => !it.jobId);
  if (!targets.length) return say('Add reels first, then apply the schedule', true);
  const start = $('rschedStart').value;
  if (!start) {
    targets.forEach(it => { it.publishAt = ''; });
    say('Publish times cleared. Reels post right after they upload');
  } else {
    const every = Math.max(0, Math.round(+$('rschedEvery').value || 0)), unit = $('rschedUnit').value;
    spread(targets, start, every, unit);
    say(`${plural(targets.length, 'reel')} scheduled from ${fmtWhen(start)}` + (targets.length > 1 ? `, ${plural(every, unit.slice(0, -1))} apart` : ''));
  }
  renderReels();
};

$('rstart').onclick = async () => {
  const pending = reels.filter(it => !it.jobId);
  if (!pending.length) return;
  const chans = activeChannels();
  if (!Object.keys(chans).length) return say('Pick at least one channel to post to', true);
  if (blockedBy(pending, reelProblems)) return;

  sending = true; updateButtons();
  try {
    // Buffer allows only so many scheduled posts per channel. Reels go out in
    // publish-time order; "stop" sends only the ones that fit, "wait" sends all
    // and the app holds the rest until slots free up.
    let toSend = pending, note = '';
    const draft = $('rdraft').checked;
    if (!draft) {
      await loadCapacity();
      if (capacity) {
        const order = pending.slice().sort(byTime);
        const fits = reelsThatFit(order, chans, freeSlots(capacity)).length, over = order.slice(fits);
        if (over.length && $('rwhenFull').value === 'stop') {
          toSend = order.slice(0, fits);
          over.forEach(it => { it.status = 'ready — Buffer full'; });
          note = `Buffer is full after ${plural(fits, 'reel')}. The other ${over.length} stay in the list, so schedule them again once earlier posts have gone out`;
        } else if (over.length)
          note = `${plural(fits, 'reel')} fit right now. The other ${over.length} go to Buffer as slots free up, so keep the app open`;
      }
    }
    for (const it of toSend) {
      const delay = trialDelay();
      const params = {
        filename: it.name,
        title: it.title,
        caption: effCaption(it).trim(),
        keyword: it.keyword.trim(),
        cta: ctaFor(it).trim(),
        cta_all: $('rctaAll').checked ? '1' : '',
        ig_mode: effIg(it),
        collabs: chans.instagram ? parseCollabs(it.collabs).join(',') : '',
        trial_delay: String(delay),
        yt_title: effYt(it).trim(),
        yt_privacy: $('rytPrivacy').value,
        publish_at: it.publishAt ? new Date(it.publishAt).toISOString() : '',
        draft: draft ? '1' : '',
        when_full: $('rwhenFull').value,
      };
      for (const [s, id] of Object.entries(chans)) params['ch_' + s] = id;
      await send(it, '/api/submit_reel', params, renderReels,
        () => { it.igMode = effIg(it); it.channels = chans; it.draft = draft; it.trialDelay = delay; });
    }
    if (toSend.every(it => it.jobId)) say(note || 'All queued. You can close this tab, uploads keep going');
  } finally {
    sending = false;
    renderReels();
    setTimeout(loadCapacity, 4000);
  }
};

// ═══════════════ Page-wide ═══════════════
function setMode(m) {
  mode = m;
  for (const [id, on] of [['beatsMode', 'beats'], ['reelsMode', 'reels'], ['queue', 'beats'], ['rqueue', 'reels']]) $(id).hidden = m !== on;
  document.querySelectorAll('#modes button').forEach(b => {
    if (b.dataset.mode === m) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  try { localStorage.setItem('beat-uploader-mode', m); } catch (e) {}
  if (m === 'reels' && !channelsLoaded) loadChannels(false);
  updateFrame();
}
document.querySelectorAll('#modes button').forEach(b => { b.onclick = () => setMode(b.dataset.mode); });

// Files can be dropped anywhere; sound goes to Beats and video to Reels
function addAny(files) {
  files = [...files];
  const audio = files.filter(f => AUDIO_RE.test(f.name)), video = files.filter(f => VIDEO_RE.test(f.name));
  const other = files.filter(f => !audio.includes(f) && !video.includes(f));
  if (audio.length && !video.length) setMode('beats');
  if (video.length && !audio.length) setMode('reels');
  if (audio.length) addFiles(audio);
  if (video.length) addReels(video);
  if (audio.length || video.length) Scene.hit();
  if (other.length) say(`Can't use ${other.map(f => f.name).join(', ')}`, true);
}
for (const id of ['file', 'rfile']) $(id).onchange = () => { addAny($(id).files); $(id).value = ''; };
const browse = () => $(mode === 'beats' ? 'file' : 'rfile').click();
$('frame').onclick = browse;                             // the button inside bubbles up to here
$('addMore').onclick = browse;

let dragDepth = 0;
const isFiles = e => [...(e.dataTransfer ? e.dataTransfer.types : [])].includes('Files');
const setDrag = on => { if (dragging !== on) { dragging = on; if (on) Scene.hit(); updateFrame(); } };
addEventListener('dragenter', e => { if (isFiles(e)) { e.preventDefault(); dragDepth++; setDrag(true); } });
addEventListener('dragover', e => { if (isFiles(e)) e.preventDefault(); });
addEventListener('dragleave', e => { if (isFiles(e) && --dragDepth <= 0) { dragDepth = 0; setDrag(false); } });
addEventListener('drop', e => { if (isFiles(e)) { e.preventDefault(); dragDepth = 0; setDrag(false); addAny(e.dataTransfer.files); } });

$('clearDone').onclick = async () => {
  await fetch('/api/clear', { method: 'POST' }).catch(() => {});
  for (const list of [items, reels])
    for (let i = list.length - 1; i >= 0; i--)
      if (list[i].jobId && (list[i].orphan || !isActive(list[i].status))) list.splice(i, 1);
  render(); renderReels();
};

let pollTimer = null;
$('quit').onclick = async () => {
  const n = items.concat(reels).filter(it => it.jobId && !it.orphan && isActive(it.status)).length;
  if (n && !confirm(`${n === 1 ? '1 upload is' : n + ' uploads are'} still going. Quitting stops ${n > 1 ? 'them' : 'it'}. Quit anyway?`)) return;
  clearInterval(pollTimer);
  await fetch('/api/quit', { method: 'POST' }).catch(() => {});
  document.body.replaceChildren(h('div', { className: 'closed' }, h('h2', { textContent: 'Closed' }), h('p', { textContent: 'You can close this tab.' })));
};
// Tell the server this tab is gone, so it can quit once the queue is empty
addEventListener('pagehide', () => { try { navigator.sendBeacon('/api/bye'); } catch (e) {} });

let serverLost = false, instance = null;
async function poll() {
  let data;
  try {
    data = await (await fetch('/api/jobs')).json();
  } catch (e) {
    if (!serverLost) { serverLost = true; say('Beat Uploader stopped running. Open it again, then reload this page', true); }
    return;
  }
  if (serverLost) { serverLost = false; say('Connected again'); }

  let beatsChanged = false, reelsChanged = false;
  if (instance !== data.instance) {
    if (instance !== null) {
      // The app restarted: its job ids now mean different beats/reels.
      for (const list of [items, reels])
        for (let i = list.length - 1; i >= 0; i--) {
          const it = list[i];
          if (!it.jobId || it.orphan) continue;
          if (it.status === 'done') it.orphan = true;
          else if (it.file) { it.jobId = null; it.status = 'ready'; }
          else list.splice(i, 1);
        }
      say('The app restarted. Anything unfinished is ready to send again');
      beatsChanged = reelsChanged = true;
    }
    instance = data.instance;
  }
  for (const [id, j] of Object.entries(data.jobs)) {
    const jid = +id, isReel = j.kind === 'reel', list = isReel ? reels : items;
    let it = list.find(x => x.jobId === jid && !x.orphan);
    if (!it) { it = isReel ? reelFromServer(jid, j) : itemFromServer(jid, j); list.push(it); }   // e.g. after a reload
    else if (j.status === it.status && j.url === it.url) continue;
    if (j.status === 'done' && it.status !== 'done') Scene.hit();
    it.status = j.status; it.url = j.url;
    if (!isReel) { it.scheme = j.scheme; it.beatstars = j.beatstars_url || it.beatstars; }
    if (isReel) reelsChanged = true; else beatsChanged = true;
  }
  if (beatsChanged) render();
  if (reelsChanged) renderReels();
  serverLog = data.log;
  updateLog();
}

// ── Start ──
remember('beat-uploader-opts', OPT_IDS, syncBeats);
remember('beat-uploader-reel-opts', R_OPT_IDS, syncReels);
buildSchemes();
Scene.init($('scene'));
setMode((() => { try { return localStorage.getItem('beat-uploader-mode') === 'reels' ? 'reels' : 'beats'; } catch (e) { return 'beats'; } })());
syncBeats(); syncReels();
// Slots free up as posts go out: refresh the readout every few minutes
setInterval(() => { if (mode === 'reels' && channelsLoaded) loadCapacity(); }, 3 * 60 * 1000);
poll();
pollTimer = setInterval(poll, 1000);
