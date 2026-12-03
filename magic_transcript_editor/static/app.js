const $ = (id) => document.getElementById(id);
const state = {
  token: '', projects: [], runtime: {}, project: null, selected: new Set(), anchor: null,
  mode: 'edit', captions: true, editing: false, activeJob: null, jobTimer: null,
  currentWord: null, drag: null, toastTimer: null, dialogSubmit: null,
  dirtyCaptions: new Map(), captionById: new Map(), wordById: new Map(), boundaryDrafts: new Map(), upload: null,
  mediaUrl: '', playbackError: false,
  navigationRequest: 0, pendingJob: null,
  mediaDecoded: false, pendingSeek: null,
};
const transcriptRender = {projectId: null, structure: [], speakers: [], nodes: new Map(), presentation: new Map(), selected: new Set()};
const player = $('player');
const terminalJobs = new Set(['complete', 'failed', 'cancelled', 'interrupted']);
const isTyping = (target) => target instanceof Element && Boolean(target.closest('input,textarea,select,[contenteditable=true]'));
const make = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
};
const time = (seconds, precision = false) => {
  const n = Math.max(0, Number(seconds) || 0);
  const h = Math.floor(n / 3600), m = Math.floor(n / 60) % 60;
  const s = precision ? (n % 60).toFixed(2).padStart(5, '0') : String(Math.floor(n % 60)).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
};
const bytes = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round((n || 0) / 1024))} KB`;
const projectUrl = (suffix = '', id = state.project?.id) => `/api/projects/${encodeURIComponent(id)}${suffix}`;
const wordText = (word) => String(word.text ?? word.original ?? '');
const selectedWords = () => (state.project?.words || []).filter((w) => state.selected.has(w.id));
const selectionText = () => selectedWords().map(wordText).filter(Boolean).join(' ');
const sourceDuration = () => Number(state.project?.media?.duration) || 0;

function notify(message, error = false) {
  $('notice-text').textContent = message;
  $('notice').classList.toggle('error', error);
  $('notice').hidden = false;
}
function toast(message) {
  clearTimeout(state.toastTimer);
  $('toast').textContent = message;
  $('toast').hidden = false;
  state.toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4200);
}
function friendlyError(error) { return error?.message || 'The local editor could not finish that action. Please try again.'; }
async function api(url, {method = 'GET', body, raw = false, refreshToken = true} = {}) {
  const headers = {};
  if (method !== 'GET') headers['X-MTE-Token'] = state.token;
  if (body !== undefined && !raw) headers['Content-Type'] = 'application/json';
  let response;
  try { response = await fetch(url, {method, headers, body: body === undefined ? undefined : raw ? body : JSON.stringify(body), cache: 'no-store'}); }
  catch { throw new Error('The local editor is disconnected. Keep this tab open, restart the editor, then retry. Your last saved edits stay on this device.'); }
  let data;
  try { data = await response.json(); }
  catch { throw new Error(`The local editor returned an unreadable response (${response.status}).`); }
  if (!response.ok) {
    if (response.status === 403 && method !== 'GET' && refreshToken) {
      const refreshed = await api('/api/bootstrap');
      state.token = refreshed.token; state.runtime = refreshed.runtime || {}; renderRuntime();
      return api(url, {method, body, raw, refreshToken: false});
    }
    const error = new Error(data.message || data.error || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return data;
}

async function bootstrap() {
  try {
    const data = await api('/api/bootstrap');
    state.token = data.token;
    state.projects = data.projects || [];
    state.runtime = data.runtime || {};
    $('app-version').textContent = data.version ? `v${data.version}` : 'LOCAL';
    renderRuntime(); renderProjects();
    $('import-media').disabled = false;
    const remembered = new URL(location.href).searchParams.get('project');
    if (remembered && state.projects.some((p) => p.id === remembered)) await openProject(remembered);
  } catch (error) {
    $('runtime-title').textContent = 'Local editor disconnected';
    $('runtime-detail').textContent = 'Restart the app and reload this page.';
    $('runtime-light').className = 'status-light unavailable';
    notify(friendlyError(error), true);
    $('import-media').disabled = true;
  }
}
function renderRuntime() {
  const runtime = state.runtime;
  $('runtime-light').className = `status-light ${runtime.ready ? 'ready' : 'unavailable'}`;
  $('runtime-title').textContent = runtime.ready ? 'Local model ready' : 'Model setup needed';
  $('runtime-detail').textContent = runtime.message || runtime.model || 'Install the documented model pack to transcribe offline.';
  $('transcribe-model-note').textContent = runtime.ready ? `${runtime.model || 'Packaged speech model'} · runs on this device. Speaker labels are assigned manually.` : runtime.message || 'Install the checksummed model pack using the instructions included with the app.';
  $('transcribe-project').disabled = !runtime.ready || Boolean(state.activeJob || state.pendingJob);
  const recovery = state.project?.transcription_recovery;
  $('transcribe-project').textContent = recovery ? recovery.can_resume ? 'Resume transcription' : 'Retry transcription' : 'Transcribe locally';
  if (recovery) $('transcribe-model-note').textContent = `${recovery.message} ${runtime.model || 'Packaged speech model'} runs on this device.`;
}
function renderProjects() {
  $('project-count').textContent = state.projects.length;
  $('no-projects').hidden = state.projects.length > 0;
  $('project-list').replaceChildren();
  for (const project of state.projects) {
    const button = make('button', `project-button${project.id === state.project?.id ? ' active' : ''}`);
    button.type = 'button';
    button.setAttribute('aria-current', project.id === state.project?.id ? 'page' : 'false');
    const copy = make('span', 'project-copy');
    copy.append(make('strong', '', project.title || 'Untitled project'), make('small', '', `${time(project.duration)} · ${Number(project.word_count) || 0} words`));
    button.append(make('span', 'project-symbol', '▤'), copy);
    button.addEventListener('click', () => openProject(project.id).catch((error) => notify(friendlyError(error), true)));
    $('project-list').append(button);
  }
}
function rememberProject(project) {
  const brief = {id: project.id, title: project.title, updated_at: project.updated_at, duration: project.duration, word_count: project.words?.length || 0};
  state.projects = [brief, ...state.projects.filter((p) => p.id !== project.id)];
}
function canReplaceProject(nextId) {
  if (!state.dirtyCaptions.size || nextId === state.project?.id) return true;
  notify('Save or reset your unsaved captions before opening another project or importing media. Your drafts are still here.');
  switchTab('captions');
  return false;
}
async function openProject(id) {
  if (state.editing) { toast('Let the current edit save before opening another project.'); return; }
  if (state.pendingJob || state.upload) { toast('Let the local task start or the import finish before opening another project.'); return false; }
  if (state.activeJob && state.activeJob.project_id !== id) {
    toast('Wait for the current local task to finish, or cancel it before switching projects.'); return;
  }
  if (!canReplaceProject(id)) return false;
  const request = ++state.navigationRequest;
  let result;
  try { result = await api(projectUrl('', id)); }
  catch (error) { if (request !== state.navigationRequest) return false; throw error; }
  if (request !== state.navigationRequest) return false;
  return setProject(result.project || result);
}
function setProject(project) {
  state.navigationRequest += 1;
  // A caption may be changed while an earlier open/import request is in flight.
  // Keep that draft and retain the requested project in the library for later.
  if (!canReplaceProject(project.id)) { rememberProject(project); renderProjects(); return false; }
  const changed = state.project?.id !== project.id;
  state.project = project;
  state.wordById = new Map((project.words || []).map((word) => [word.id, word]));
  state.captionById = new Map((project.caption_cues || []).map((cue) => [cue.id, cue]));
  if (changed) {
    player.pause(); state.selected.clear(); state.anchor = null; state.dirtyCaptions.clear(); state.boundaryDrafts.clear();
    state.currentWord = null; state.mode = 'edit';
    $('join-player').pause(); $('join-preview').hidden = true;
    const url = new URL(location.href); url.searchParams.set('project', project.id); history.replaceState(null, '', url);
  }
  const mediaUrl = project.playback?.status === 'ready' ? `${projectUrl('/playback')}?v=${encodeURIComponent(project.playback.sha256)}` : projectUrl('/media');
  if (changed || state.mediaUrl !== mediaUrl) {
    const position = changed ? 0 : state.pendingSeek?.position ?? player.currentTime ?? 0;
    player.pause(); state.mediaUrl = mediaUrl; state.playbackError = false;
    state.mediaDecoded = false; state.pendingSeek = {position};
    player.src = mediaUrl; player.load();
  }
  state.selected = new Set([...state.selected].filter((id) => state.wordById.has(id)));
  if (!state.activeJob && project.active_jobs?.length) {
    const job = project.active_jobs[0];
    state.activeJob = {...job, failures: 0, payload: {}};
    $('job-panel').hidden = false; $('job-title').textContent = jobTitle(job.kind);
    $('job-message').textContent = job.message || 'Reconnected to the local task.';
    $('job-progress').removeAttribute('value'); $('cancel-job').disabled = false;
    clearTimeout(state.jobTimer); state.jobTimer = setTimeout(pollJob, 100);
  }
  rememberProject(project); renderProject(); renderProjects();
  if (changed && project.recovery_notice) notify(String(project.recovery_notice));
  return true;
}
function renderProject() {
  const p = state.project;
  $('empty-state').hidden = true; $('editor').hidden = false;
  document.title = `${p.title || 'Untitled project'} · Magic Transcript Editor`;
  $('project-title').textContent = p.title || 'Untitled project';
  $('project-meta').textContent = `${p.media?.has_video ? 'Video' : 'Audio'} · ${time(sourceDuration())} source · ${time(p.duration)} current edit`;
  $('save-project').href = projectUrl('/portable');
  $('save-project').setAttribute('download', `${p.title || 'project'}.mhte`);
  $('save-status').textContent = 'Saved locally'; $('save-status').classList.remove('saving');
  $('word-count').textContent = `${(p.words || []).length.toLocaleString()} words`;
  const timingWarnings = (p.words || []).filter((w) => w.timing_warnings?.length).length;
  $('timing-review').hidden = timingWarnings === 0;
  $('timing-review').textContent = `${timingWarnings} ${timingWarnings === 1 ? 'word has' : 'words have'} uncertain timing. Dotted words need a listen before cutting.`;
  renderRecognitionWarnings();
  $('caption-count').textContent = (p.caption_cues || []).length;
  $('untranscribed').hidden = Boolean(p.words?.length);
  $('transcript').hidden = !p.words?.length;
  $('transcript-footer').hidden = !p.words?.length;
  $('speaker-settings').disabled = !p.words?.length;
  $('audio-art').hidden = Boolean(p.media?.has_video);
  $('seek-range').max = sourceDuration() || 1;
  $('edit-duration').textContent = time(p.duration);
  $('export-project').disabled = !p.ranges?.length || Boolean(state.activeJob || state.pendingJob);
  $('undo-edit').disabled = state.editing || !p.history?.can_undo;
  $('redo-edit').disabled = state.editing || !p.history?.can_redo;
  renderTranscript(); renderSelection(); renderCuts(); renderCaptions(); renderFiles(); renderMode(); renderRuntime(); updatePlayback();
}
function renderRecognitionWarnings() {
  const root = $('recognition-review');
  const warnings = state.project.transcription?.stitch_warnings || [];
  root.hidden = warnings.length === 0; root.replaceChildren();
  if (!warnings.length) return;
  root.append(make('span', '', `${warnings.length} transcript ${warnings.length === 1 ? 'join needs' : 'joins need'} review. Listen to highlighted speech before correcting or cutting.`));
  for (const warning of warnings) {
    const position = Math.max(0, Number(warning.overlap_start ?? warning.boundary_seconds - 2));
    const button = make('button', '', `Listen near ${time(warning.boundary_seconds)}`);
    button.type = 'button';
    button.addEventListener('click', () => {
      state.mode = 'source'; renderMode(); switchTab('transcript'); seekSource(position, true);
      const target = (warning.affected_word_ids || []).find((id) => state.wordById.has(id));
      if (target !== undefined) $('transcript').querySelector(`[data-word-id="${target}"]`)?.scrollIntoView({block: 'center'});
    });
    root.append(button);
  }
}
function updateTranscriptWord(button, word) {
  const text = wordText(word), timing = word.timing_warnings || [], assembly = word.assembly_warnings || [];
  const next = {text, cut: Boolean(word.cut), empty: !text, timing: timing.length > 0, assembly: assembly.length > 0,
    original: word.original, timingText: timing.join(' '), assemblyText: assembly.join(' ')};
  const previous = transcriptRender.presentation.get(word.id);
  if (!previous || previous.text !== next.text) button.textContent = text;
  for (const [key, name] of [['cut', 'cut'], ['empty', 'empty-anchor'], ['timing', 'timing-warning'], ['assembly', 'assembly-warning']]) {
    if (!previous || previous[key] !== next[key]) button.classList.toggle(name, next[key]);
  }
  if (!previous || previous.text !== text || previous.cut !== next.cut) {
    button.setAttribute('aria-label', `${text || 'Corrected word anchor'}, ${time(word.start, true)}${word.cut ? ', cut from media' : ''}`);
  }
  if (!previous || Object.keys(next).some((key) => previous[key] !== next[key])) {
    button.title = `${time(word.start, true)} source${word.cut ? ' · cut from media' : ''}${word.original && word.original !== text ? ` · originally “${word.original}”` : ''}`;
    if (next.timing) button.title += ` · ${next.timingText}`;
    if (next.assembly) button.title += ` · Speech needs review: ${next.assemblyText}`;
    transcriptRender.presentation.set(word.id, next);
  }
}
function renderTranscript() {
  const root = $('transcript'), words = state.project.words || [], speakers = Object.entries(state.project.speakers || {});
  const focusedWord = document.activeElement?.closest?.('.word');
  const focusedId = focusedWord && root.contains(focusedWord) ? focusedWord.dataset.wordId : null;
  const sameStructure = transcriptRender.projectId === state.project.id && transcriptRender.structure.length === words.length &&
    transcriptRender.speakers.length === speakers.length && speakers.every(([id, name], index) => {
      const previous = transcriptRender.speakers[index]; return previous[0] === id && previous[1] === name;
    }) && words.every((word, index) => {
      const previous = transcriptRender.structure[index];
      return previous.id === word.id && previous.start === word.start && previous.end === word.end && previous.speaker === word.speaker;
    });
  if (sameStructure) {
    for (const word of words) updateTranscriptWord(transcriptRender.nodes.get(word.id), word);
    if (focusedId !== null) focusedWord.focus({preventScroll: true});
    return;
  }
  const scroll = root.scrollTop;
  root.replaceChildren();
  transcriptRender.projectId = state.project.id;
  transcriptRender.structure = words.map(({id, start, end, speaker}) => ({id, start, end, speaker}));
  transcriptRender.speakers = speakers;
  transcriptRender.nodes.clear(); transcriptRender.presentation.clear(); transcriptRender.selected.clear();
  let block, wordsNode, previous, count = 0;
  for (const word of words) {
    const gap = previous ? word.start - previous.end : 0;
    if (!previous || previous.speaker !== word.speaker || gap > 2 || count >= 58) {
      block = make('div', 'transcript-block');
      const speaker = state.project.speakers?.[word.speaker] || 'Unassigned speaker';
      const alt = word.speaker && Object.keys(state.project.speakers || {}).indexOf(word.speaker) % 2 === 1;
      const line = make('div', 'speaker-line');
      const badge = make('span', `speaker-badge${alt ? ' speaker-alt' : ''}`, speaker.split(/\s+/).map((s) => s[0]).slice(0, 2).join('').toUpperCase());
      badge.setAttribute('aria-hidden', 'true');
      line.append(badge, make('span', `speaker-label${alt ? ' speaker-alt' : ''}`, speaker), make('span', 'timestamp', time(word.start)));
      wordsNode = make('div', 'transcript-words');
      block.append(line, wordsNode); root.append(block); count = 0;
    }
    const id = word.id, button = make('button', 'word');
    button.type = 'button'; button.dataset.wordId = id;
    button.setAttribute('aria-pressed', 'false');
    transcriptRender.nodes.set(id, button); updateTranscriptWord(button, word);
    if (state.currentWord === id) button.classList.add('current');
    button.addEventListener('pointerdown', onWordPointerDown);
    button.addEventListener('keydown', onWordKeyDown);
    button.addEventListener('click', (event) => {
      if (event.detail === 0) chooseWord(id, event.shiftKey, true);
    });
    wordsNode.append(button); previous = word; count += 1;
  }
  if (!transcriptRender.nodes.has(state.currentWord)) state.currentWord = null;
  root.scrollTop = scroll;
  if (focusedId !== null) transcriptRender.nodes.get(Number(focusedId))?.focus({preventScroll: true});
}
function chooseWord(id, extend = false, seek = true) {
  if (extend && state.anchor !== null) selectRange(state.anchor, id);
  else { state.anchor = id; state.selected = new Set(state.wordById.get(id)?.correction_group_ids || [id]); renderSelection(); }
  if (seek) {
    const word = state.wordById.get(id);
    if (word?.cut && state.mode !== 'source') { state.mode = 'source'; renderMode(); }
    seekSource(word?.start || 0, false);
  }
}
function selectRange(first, last) {
  const words = state.project.words || [];
  const a = words.findIndex((w) => w.id === first), b = words.findIndex((w) => w.id === last);
  if (a < 0 || b < 0) return;
  state.selected = new Set(words.slice(Math.min(a,b), Math.max(a,b) + 1).flatMap((w) => w.correction_group_ids || [w.id]));
  renderSelection();
}
function onWordPointerDown(event) {
  if (event.button !== 0 || event.pointerType === 'touch') return;
  event.preventDefault();
  const id = Number(event.currentTarget.dataset.wordId);
  chooseWord(id, event.shiftKey, true); event.currentTarget.focus({preventScroll: true});
  state.drag = {anchor: state.anchor, pointerId: event.pointerId};
}
document.addEventListener('pointermove', (event) => {
  if (!state.drag || !(event.buttons & 1)) return;
  const target = document.elementFromPoint(event.clientX, event.clientY)?.closest('.word');
  if (target) selectRange(state.drag.anchor, Number(target.dataset.wordId));
});
document.addEventListener('pointerup', () => { state.drag = null; });
document.addEventListener('pointercancel', () => { state.drag = null; });
$('transcript').addEventListener('click', (event) => {
  if (event.pointerType !== 'touch') return;
  const target = event.target.closest('.word');
  if (target && event.detail > 0) chooseWord(Number(target.dataset.wordId), event.shiftKey, true);
});
function onWordKeyDown(event) {
  const id = Number(event.currentTarget.dataset.wordId), words = state.project.words || [];
  const index = words.findIndex((w) => w.id === id);
  let next;
  if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = Math.min(words.length - 1, index + 1);
  if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = Math.max(0, index - 1);
  if (event.key === 'Home') next = 0;
  if (event.key === 'End') next = words.length - 1;
  if (next === undefined) return;
  event.preventDefault();
  const word = words[next];
  chooseWord(word.id, event.shiftKey, !event.shiftKey);
  $('transcript').querySelector(`[data-word-id="${word.id}"]`)?.focus({preventScroll: false});
}
function renderSelection() {
  const words = selectedWords(), count = words.length;
  if (transcriptRender.projectId === state.project?.id) {
    for (const id of transcriptRender.selected) {
      if (state.selected.has(id)) continue;
      const node = transcriptRender.nodes.get(id);
      node?.classList.remove('selected'); node?.setAttribute('aria-pressed', 'false');
      transcriptRender.selected.delete(id);
    }
    for (const id of state.selected) {
      if (transcriptRender.selected.has(id)) continue;
      const node = transcriptRender.nodes.get(id);
      if (!node) continue;
      node.classList.add('selected'); node.setAttribute('aria-pressed', 'true');
      transcriptRender.selected.add(id);
    }
  }
  $('selection-label').textContent = count ? `${count.toLocaleString()} ${count === 1 ? 'word' : 'words'} · ${time(words[0].start)}–${time(words.at(-1).end)}` : 'Select words to edit';
  $('cut-selection').disabled = state.editing || !words.some((w) => !w.cut);
  $('restore-selection').disabled = state.editing || !words.some((w) => w.cut);
  $('correct-text').disabled = state.editing || !count;
  const select = $('assign-speaker');
  select.replaceChildren(make('option', '', 'Speaker')); select.firstChild.value = '';
  for (const [id, name] of Object.entries(state.project?.speakers || {})) {
    const option = make('option', '', name); option.value = id; select.append(option);
  }
  select.disabled = state.editing || !count;
}
async function edit(action, args = {}, success) {
  if (!state.project || state.editing) return false;
  if (action !== 'caption' && state.dirtyCaptions.size) {
    notify('Save your caption drafts before changing the project. Unsaved changes are marked in the Captions tab.'); switchTab('captions'); return false;
  }
  state.editing = true; renderSelection();
  $('save-status').textContent = 'Saving…'; $('save-status').classList.add('saving');
  try {
    const result = await api(projectUrl('/edit'), {method: 'POST', body: {revision: state.project.revision, action, ...args}});
    setProject(result.project || result);
    if (success) toast(success);
    const warnings = state.project.caption_warnings;
    if (warnings?.length) notify(`Review captions after this media edit. ${warnings.map((w) => typeof w === 'string' ? w : w.message || 'A caption timing needs review.').join(' ')}`);
    return true;
  } catch (error) {
    if (error.status === 409) {
      try {
        const refreshed = await api(projectUrl()); setProject(refreshed.project || refreshed);
        notify('This project changed in another window. The latest saved version is loaded. Review your selection and try the edit again.');
      } catch (refreshError) { notify(friendlyError(refreshError), true); }
    } else notify(friendlyError(error), true);
    $('save-status').textContent = 'Edit not saved';
    return false;
  } finally { state.editing = false; renderSelection(); $('undo-edit').disabled = !state.project.history?.can_undo; $('redo-edit').disabled = !state.project.history?.can_redo; }
}
async function cutSelection() {
  const ids = selectedWords().filter((w) => !w.cut).map((w) => w.id);
  if (ids.length) await edit('cut', {word_ids: ids}, `${ids.length} ${ids.length === 1 ? 'word' : 'words'} cut from media. The source is preserved.`);
}
async function restoreSelection() {
  const ids = selectedWords().filter((w) => w.cut).map((w) => w.id);
  if (ids.length) await edit('restore', {word_ids: ids}, 'Selected media restored.');
}
function renderCuts() {
  const cuts = state.project.cuts || [];
  $('cut-count').textContent = cuts.length ? `${cuts.length} ${cuts.length === 1 ? 'cut' : 'cuts'} · ${time(Math.max(0, sourceDuration() - state.project.duration))} removed` : 'No cuts yet';
  $('no-cuts').hidden = cuts.length > 0; $('cut-list').replaceChildren();
  cuts.forEach((cut, index) => {
    const card = make('article', 'cut-card');
    card.dataset.cutId = cut.id;
    const top = make('div', 'cut-card-top');
    top.append(make('span', 'cut-card-index', `CUT ${String(index + 1).padStart(2, '0')}`), make('span', 'cut-card-time', `${time(cut.start, true)} → ${time(cut.end, true)}`));
    const quote = (cut.word_ids || []).map((id) => wordText(state.wordById.get(id) || {})).filter(Boolean).join(' ');
    const actions = make('div', 'cut-card-actions');
    const preview = make('button', '', '▶ Preview join'); preview.type = 'button'; preview.disabled = Boolean(state.activeJob || state.pendingJob);
    preview.addEventListener('click', () => previewCut(cut));
    const boundary = make('button', '', 'Adjust'); boundary.type = 'button'; boundary.addEventListener('click', () => boundaryDialog(cut));
    const restore = make('button', '', 'Restore'); restore.type = 'button';
    restore.addEventListener('click', () => edit('restore_cut', {cut_id: cut.id}, 'Cut restored.'));
    actions.append(preview, boundary, restore); card.append(top, make('p', '', quote || 'Media between the selected boundaries'), actions); $('cut-list').append(card);
  });
}
function sourceToEdit(position) {
  const ranges = state.project?.ranges || [];
  for (const range of ranges) {
    if (position < range.source_start) return range.edit_start;
    if (position <= range.source_end) return range.edit_start + Math.max(0, position - range.source_start);
  }
  return Number(state.project?.duration) || 0;
}
function editToSource(position) {
  const ranges = state.project?.ranges || [];
  for (const range of ranges) if (position <= range.edit_end) return range.source_start + Math.max(0, position - range.edit_start);
  return ranges.at(-1)?.source_end || 0;
}
function sourceFrameDuration() {
  const rate = String(state.project?.media?.fps || 25).split('/').map(Number);
  const fps = rate.length === 2 ? rate[0] / rate[1] : rate[0];
  return Number.isFinite(fps) && fps > 0 ? 1 / fps : 0.04;
}
function nextRetained(position) {
  for (const range of state.project?.ranges || []) {
    if (position < range.source_start) return range.source_start;
    const tolerance = Math.min(0.018, sourceFrameDuration() / 2, (range.source_end - range.source_start) / 4);
    if (position < range.source_end - tolerance) return position;
  }
  return null;
}
function seekSource(seconds, play = false) {
  if (!state.project) return;
  const value = Math.min(sourceDuration(), Math.max(0, Number(seconds) || 0));
  if (!state.mediaDecoded) state.pendingSeek = {position: value};
  else if (Math.abs(player.currentTime - value) > 0.0001) player.currentTime = value;
  updatePlayback();
  if (play) playMedia();
}
function retainedPreviewPosition(position) {
  if (state.mode !== 'edit' || !state.project?.ranges?.length) return position;
  const next = nextRetained(position);
  const last = state.project.ranges.at(-1);
  const frame = sourceFrameDuration();
  return next === null ? Math.max(last.source_start, last.source_end - frame) : next;
}
function reconcileEditPreview() {
  if (!state.mediaDecoded || !state.project || !player.paused) return;
  const position = player.currentTime || 0;
  const target = retainedPreviewPosition(position);
  if (Math.abs(target - position) > 0.0001) player.currentTime = target;
}
function renderMode() {
  $('mode-edit').setAttribute('aria-pressed', state.mode === 'edit' ? 'true' : 'false');
  $('mode-source').setAttribute('aria-pressed', state.mode === 'source' ? 'true' : 'false');
  $('preview-note').textContent = state.mode === 'edit' ? 'Playback skips cut ranges. Rendered join previews show the final cut.' : 'Source audition includes all original media, including struck-through words.';
  if (state.project?.playback?.status === 'ready') $('preview-note').textContent += ' Playing a local playback copy; your original is preserved.';
  $('playback-repair').hidden = !state.playbackError;
  $('prepare-playback').disabled = Boolean(state.activeJob || state.pendingJob);
  const empty = state.mode === 'edit' && state.project && !state.project.ranges?.length;
  $('empty-edit').hidden = !empty;
  if (empty) player.pause();
  reconcileEditPreview();
}
async function playMedia() {
  if (!state.project) return;
  const mediaUrl = state.mediaUrl;
  $('join-player').pause();
  if (state.mode === 'edit') {
    if (!state.project.ranges?.length) { toast('Restore some media before playing the current edit.'); return; }
    const next = nextRetained(state.pendingSeek?.position ?? player.currentTime);
    const target = next === null ? state.project.ranges[0].source_start : next;
    if (!state.mediaDecoded) state.pendingSeek = {position: target};
    else if (Math.abs(player.currentTime - target) > 0.0001) player.currentTime = target;
  }
  try { await player.play(); } catch (error) {
    if (state.mediaUrl !== mediaUrl || (error?.name === 'AbortError' && player.paused)) return;
    notify(`Playback could not start. ${friendlyError(error)}`, true);
  }
}
function updatePlayback() {
  if (!state.project) return;
  let position = player.currentTime || 0;
  if (state.mediaDecoded && !player.paused && state.mode === 'edit') {
    const next = nextRetained(position);
    if (next === null) { player.pause(); position = state.project.ranges?.at(-1)?.source_end || 0; }
    else if (Math.abs(next - position) > 0.02) { player.currentTime = next; position = next; }
  }
  $('seek-range').value = position;
  $('edit-position').textContent = time(sourceToEdit(position));
  $('source-position').textContent = `Source ${time(position)}`;
  const words = state.project.words || [];
  let lo = 0, hi = words.length - 1, candidate = null;
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (words[mid].start <= position) { candidate = words[mid]; lo = mid + 1; } else hi = mid - 1; }
  const current = candidate && candidate.end >= position ? candidate.id : null;
  if (state.currentWord !== current) {
    $('transcript').querySelector('.word.current')?.classList.remove('current');
    if (current !== null) $('transcript').querySelector(`[data-word-id="${current}"]`)?.classList.add('current');
    state.currentWord = current;
  }
  const cue = state.captions && state.mode === 'edit' && (state.project.caption_cues || []).find((c) => c.start <= sourceToEdit(position) && c.end > sourceToEdit(position));
  $('caption-overlay').hidden = !cue;
  if (cue) $('caption-overlay').textContent = cue.text;
}
function updatePlayButton() { $('play-pause').textContent = player.paused ? '▶' : 'Ⅱ'; $('play-pause').setAttribute('aria-label', player.paused ? 'Play' : 'Pause'); }
player.addEventListener('timeupdate', updatePlayback); player.addEventListener('seeked', updatePlayback); player.addEventListener('loadedmetadata', updatePlayback);
player.addEventListener('play', updatePlayButton); player.addEventListener('pause', updatePlayButton); player.addEventListener('ended', updatePlayButton);
player.addEventListener('loadeddata', () => {
  if (!state.project || player.readyState < 2) return;
  if (!state.mediaDecoded) {
    state.mediaDecoded = true;
    const position = retainedPreviewPosition(state.pendingSeek?.position ?? player.currentTime ?? 0);
    state.pendingSeek = null;
    if (Math.abs(player.currentTime - position) > 0.0001) player.currentTime = position;
  }
  // Some browsers decode an MKV audio track but silently omit its video.
  state.playbackError = Boolean(state.project.media?.has_video && !player.videoWidth);
  renderMode();
  if (state.playbackError) notify('This browser can read the audio but cannot show the source video. Choose Make playback copy to prepare both on this device. Your original stays intact.');
});
player.addEventListener('error', () => {
  if (!state.project) return;
  state.playbackError = true; renderMode();
  notify('This browser needs a playback copy for this source. Choose Make playback copy to prepare it on this device. Your original stays intact.');
});
let animation;
function playbackFrame() { if (!player.paused) updatePlayback(); animation = requestAnimationFrame(playbackFrame); }
animation = requestAnimationFrame(playbackFrame);

function field(label, {value = '', type = 'text', multiline = false, hint, min, max, step, required = true} = {}) {
  const wrapper = make('div', 'dialog-field');
  const input = make(multiline ? 'textarea' : 'input');
  const id = `dialog-input-${$('dialog-fields').querySelectorAll('input,textarea').length}`;
  input.id = id; input.value = String(value); input.required = required;
  if (!multiline) input.type = type;
  if (min !== undefined) input.min = min;
  if (max !== undefined) input.max = max;
  if (step !== undefined) input.step = step;
  const labelNode = make('label', '', label); labelNode.htmlFor = id;
  wrapper.append(labelNode, input); if (hint) wrapper.append(make('small', '', hint));
  $('dialog-fields').append(wrapper); return input;
}
function dialog({title, description, submit = 'Save', build, onSubmit}) {
  $('dialog-title').textContent = title; $('dialog-description').textContent = description || '';
  $('dialog-submit').textContent = submit; $('dialog-submit').hidden = !onSubmit;
  $('dialog-submit').disabled = false;
  $('dialog-cancel').textContent = onSubmit ? 'Cancel' : 'Done';
  $('dialog-error').hidden = true; $('dialog-fields').replaceChildren(); state.dialogSubmit = onSubmit;
  build?.(); $('edit-dialog').showModal();
  const input = $('dialog-fields').querySelector('input,textarea'); if (input) { input.focus(); input.select?.(); }
}
function closeDialog() { for (const video of $('dialog-fields').querySelectorAll('video')) video.pause(); if ($('edit-dialog').open) $('edit-dialog').close(); state.dialogSubmit = null; }
$('dialog-form').addEventListener('submit', async (event) => {
  event.preventDefault(); if (!state.dialogSubmit) { closeDialog(); return; }
  $('dialog-submit').disabled = true; $('dialog-error').hidden = true;
  try { if (await state.dialogSubmit() !== false) closeDialog(); }
  catch (error) { $('dialog-error').textContent = friendlyError(error); $('dialog-error').hidden = false; }
  finally { $('dialog-submit').disabled = false; }
});
function correctDialog() {
  const ids = selectedWords().map((word) => word.id); if (!ids.length) return;
  let input;
  dialog({title: 'Correct transcript text', description: 'Fix a recognition error or punctuation. This changes the displayed transcript and captions. Your audio, timing, and cuts stay the same.', submit: 'Correct text', build() {
    $('dialog-fields').append(make('div', 'dialog-quote', selectionText() || 'Selected source anchors'));
    input = field('Corrected text', {value: selectionText(), multiline: true, required: false, hint: 'To remove footage, close this dialog and use Cut media.'});
  }, onSubmit: () => edit('correct', {word_ids: ids, text: input.value}, 'Transcript text corrected. Media is unchanged.')});
}
function speakerDialog() {
  const inputs = [];
  dialog({title: 'Name your speakers', description: 'Speaker labels are manual. Recognition does not identify who is speaking. Name a speaker, then select their words and use the Speaker menu to assign them. Unassigned words stay unassigned.', submit: 'Save names', build() {
    const speakers = Object.entries(state.project.speakers || {});
    const used = new Set(speakers.map(([id]) => id));
    let number = 0;
    const addField = (id, name, original = name) => {
      const unassigned = id === 's1' && name === 'Unassigned';
      const input = field(unassigned ? 'Unassigned speech' : `Speaker ${++number} name`, {
        value: name,
        hint: unassigned ? 'This label stays until you explicitly assign selected words to a named speaker.' : undefined,
      });
      input.maxLength = 100; input.readOnly = unassigned;
      if (unassigned) input.setAttribute('aria-readonly', 'true');
      else inputs.push({id, original, input});
      return input;
    };
    for (const [id, name] of speakers) addField(id, name);
    const actions = make('div', 'dialog-extra-actions');
    const add = make('button', 'button subtle small', 'Add speaker'); add.type = 'button';
    const updateAdd = () => { add.disabled = used.size >= 99; };
    add.addEventListener('click', () => {
      const id = Array.from({length: 99}, (_, index) => `s${index + 1}`).find((id) => !used.has(id));
      if (!id) return;
      used.add(id);
      const input = addField(id, `Speaker ${number + 1}`, null);
      $('dialog-fields').append(actions); updateAdd(); input.focus(); input.select();
    });
    actions.append(add); $('dialog-fields').append(actions); updateAdd();
  }, onSubmit: async () => {
    if (inputs.some(({input}) => !input.value.trim() || input.value.trim().length > 100)) throw new Error('Speaker names must be 1 to 100 characters.');
    for (const entry of inputs) {
      const name = entry.input.value.trim();
      if (name !== entry.original) {
        if (!await edit('rename_speaker', {speaker: entry.id, name})) return false;
        entry.original = name;
      }
    }
    toast('Speaker names saved.'); return true;
  }});
}
function boundaryDialog(cut) {
  let start, end;
  const draft = state.boundaryDrafts.get(cut.id) || {start: Number(cut.start).toFixed(3), end: Number(cut.end).toFixed(3), previewed: null};
  state.boundaryDrafts.set(cut.id, draft);
  dialog({title: 'Refine this cut', description: 'Adjust the removed range in source seconds. Preview the proposed join before applying it. The original recording is preserved.', submit: 'Apply boundary', build() {
    start = field('Cut starts at (source seconds)', {value: draft.start, type: 'number', min: 0, max: sourceDuration(), step: '0.001'});
    end = field('Cut ends at (source seconds)', {value: draft.end, type: 'number', min: 0, max: sourceDuration(), step: '0.001', hint: 'Boundaries are rounded to source frames. Check that neighboring speech stays intact.'});
    const remember = () => { draft.start = start.value; draft.end = end.value; $('dialog-submit').disabled = draft.previewed !== `${Number(start.value)}:${Number(end.value)}`; };
    start.addEventListener('input', remember); end.addEventListener('input', remember); remember();
    const actions = make('div', 'dialog-extra-actions'), preview = make('button', 'button subtle small', '▶ Preview proposed join');
    preview.type = 'button'; preview.disabled = Boolean(state.activeJob || state.pendingJob);
    preview.addEventListener('click', async () => {
      if (!(Number(end.value) > Number(start.value))) { $('dialog-error').textContent = 'The end must be after the start.'; $('dialog-error').hidden = false; return; }
      const started = await previewCut(cut, {start: Number(start.value), end: Number(end.value)});
      if (started) { preview.disabled = true; preview.textContent = 'Rendering locally…'; }
    });
    actions.append(preview, make('p', '', 'Play the proposed join before applying. Preview does not save a media edit.')); $('dialog-fields').append(actions);
    const previewArea = make('div', 'boundary-join'); previewArea.id = 'boundary-join'; previewArea.dataset.cutId = cut.id; previewArea.hidden = true; $('dialog-fields').append(previewArea);
  }, onSubmit: () => {
    if (!(Number(end.value) > Number(start.value))) throw new Error('The end must be after the start.');
    if (draft.previewed !== `${Number(start.value)}:${Number(end.value)}`) throw new Error('Preview and play this proposed join before applying its boundaries.');
    return edit('cut_boundary', {cut_id: cut.id, start: Number(start.value), end: Number(end.value)}, 'Cut boundaries saved.');
  }});
}

function renderCaptions() {
  const list = $('captions-list'), scroll = $('captions-panel').scrollTop; list.replaceChildren();
  const cues = state.project.caption_cues || [];
  const cueIds = new Set(cues.map((cue) => cue.id));
  const orphanDrafts = [...state.dirtyCaptions].filter(([id]) => !cueIds.has(id));
  if (!cues.length && !orphanDrafts.length) { list.append(make('p', 'captions-empty', 'Transcribe and keep some media to create captions.')); return; }
  for (const [index, cue] of cues.entries()) {
    const dirty = state.dirtyCaptions.get(cue.id);
    const row = make('div', 'caption-row'), fields = make('div', 'caption-fields'), times = make('div', 'caption-time-fields');
    row.append(make('span', 'caption-number', String(index + 1).padStart(2, '0')));
    const start = make('input'), end = make('input'), text = make('textarea');
    start.type = end.type = 'number'; start.min = end.min = '0'; start.step = end.step = '0.001'; start.max = end.max = String(state.project.duration);
    start.value = dirty?.start ?? Number(cue.start).toFixed(3); end.value = dirty?.end ?? Number(cue.end).toFixed(3);
    start.setAttribute('aria-label', `Caption ${index + 1} start in edited seconds`); end.setAttribute('aria-label', `Caption ${index + 1} end in edited seconds`);
    text.value = dirty?.text ?? cue.text; text.setAttribute('aria-label', `Caption ${index + 1} text`); text.rows = 2;
    times.append(start, make('span', '', '→'), end, make('span', '', 'edited seconds'));
    const actions = make('div', 'caption-actions'), listen = make('button', '', '▶ Listen'), save = make('button', 'save-caption', 'Save caption'), reset = make('button', '', 'Reset'), label = make('span', '', dirty ? 'Unsaved changes' : cue.overridden ? 'Edited caption' : 'From transcript');
    listen.type = save.type = reset.type = 'button'; save.disabled = !dirty; reset.hidden = !dirty;
    const changed = () => {
      const sourceWords = (cue.word_ids || []).map((id) => state.wordById.get(id)).filter(Boolean);
      const context = dirty?.context || {text: cue.text, word_ids: [...(cue.word_ids || [])],
        source_start: sourceWords[0]?.start, source_end: sourceWords.at(-1)?.correction_range_end ?? sourceWords.at(-1)?.end};
      state.dirtyCaptions.set(cue.id, {start: start.value, end: end.value, text: text.value, context});
      save.disabled = false; reset.hidden = false; label.textContent = 'Unsaved changes';
    };
    for (const input of [start, end, text]) input.addEventListener('input', changed);
    listen.addEventListener('click', () => { state.mode = 'edit'; renderMode(); seekSource(editToSource(Number(start.value)), true); });
    reset.addEventListener('click', () => { state.dirtyCaptions.delete(cue.id); start.value = Number(cue.start).toFixed(3); end.value = Number(cue.end).toFixed(3); text.value = cue.text; save.disabled = true; reset.hidden = true; label.textContent = cue.overridden ? 'Edited caption' : 'From transcript'; });
    save.addEventListener('click', async () => {
      if (!(Number(end.value) > Number(start.value)) || Number(start.value) < 0 || Number(end.value) > state.project.duration + 0.001) { notify('Caption timing must stay within the current edit, with the end after the start.', true); return; }
      const draft = state.dirtyCaptions.get(cue.id); if (!draft) return; state.dirtyCaptions.delete(cue.id);
      if (!await edit('caption', {cue_id: cue.id, text: text.value, start: Number(start.value), end: Number(end.value)}, 'Caption saved. Media is unchanged.')) {
        if (!state.dirtyCaptions.has(cue.id)) state.dirtyCaptions.set(cue.id, draft);
        renderCaptions();
      }
    });
    actions.append(listen, save, reset, label); fields.append(times, text, actions); row.append(fields); list.append(row);
  }
  for (const [id, draft] of orphanDrafts) {
    const row = make('div', 'caption-row caption-conflict'), fields = make('div', 'caption-fields'), times = make('div', 'caption-time-fields');
    row.setAttribute('role', 'group'); row.setAttribute('aria-label', `Unsaved caption draft ${id}`);
    row.append(make('span', 'caption-number', 'Draft'));
    fields.append(make('p', 'caption-conflict-note', 'These source words changed in another window. This draft is preserved. Restore the same media and caption anchors before applying it, or discard this local draft to continue editing.'));
    const context = draft.context;
    if (context?.text) fields.append(make('p', 'caption-conflict-context', `Original caption: ${context.text}`));
    const sourceContext = Number.isFinite(context?.source_start) && Number.isFinite(context?.source_end)
      ? `Source ${time(context.source_start, true)} to ${time(context.source_end, true)}. ` : '';
    fields.append(make('p', 'caption-conflict-context', `${sourceContext}Caption anchors: ${id}. Times below belong to the previous edit.`));
    const start = make('input'), end = make('input'), text = make('textarea');
    start.type = end.type = 'number'; start.min = end.min = '0'; start.step = end.step = '0.001';
    start.value = draft.start; end.value = draft.end; text.value = draft.text; text.rows = 2;
    start.setAttribute('aria-label', `Draft ${id} start in previous edited seconds`);
    end.setAttribute('aria-label', `Draft ${id} end in previous edited seconds`);
    text.setAttribute('aria-label', `Draft ${id} text`);
    const changed = () => state.dirtyCaptions.set(id, {...state.dirtyCaptions.get(id), start: start.value, end: end.value, text: text.value});
    for (const input of [start, end, text]) input.addEventListener('input', changed);
    times.append(start, make('span', '', '→'), end, make('span', '', 'previous edited seconds'));
    const actions = make('div', 'caption-actions'), save = make('button', 'save-caption', 'Save caption'), discard = make('button', '', 'Discard draft');
    save.type = discard.type = 'button'; save.disabled = true;
    save.setAttribute('aria-label', `Draft ${id} cannot be saved until its caption anchors are restored`);
    discard.setAttribute('aria-label', `Discard local caption draft ${id}`);
    discard.addEventListener('click', () => {
      const discarded = state.dirtyCaptions.get(id); if (!discarded) return;
      state.dirtyCaptions.delete(id);
      const undo = make('button', '', 'Undo discard'); undo.type = 'button';
      undo.setAttribute('aria-label', `Undo discard of local caption draft ${id}`);
      undo.addEventListener('click', () => {
        if (!state.dirtyCaptions.has(id)) state.dirtyCaptions.set(id, discarded);
        renderCaptions();
      });
      fields.replaceChildren(make('p', 'caption-conflict-note', 'Local draft discarded. Your saved captions and media are unchanged.'), undo); undo.focus();
    });
    actions.append(save, discard); fields.append(times, text, actions); row.append(fields); list.append(row);
  }
  $('captions-panel').scrollTop = scroll;
}
function switchTab(tab) {
  const transcript = tab === 'transcript';
  $('transcript-tab').setAttribute('aria-selected', transcript ? 'true' : 'false'); $('captions-tab').setAttribute('aria-selected', transcript ? 'false' : 'true');
  $('transcript-tab').tabIndex = transcript ? 0 : -1; $('captions-tab').tabIndex = transcript ? -1 : 0;
  $('transcript-panel').hidden = !transcript; $('captions-panel').hidden = transcript;
}
function safeOutputUrl(file) {
  if (file.name) return projectUrl(`/files/${encodeURIComponent(file.name)}`);
  if (typeof file.url === 'string' && file.url.startsWith(projectUrl('/files/'))) return file.url;
  return null;
}
function renderFiles() {
  const files = state.project.files || [];
  $('exports-section').hidden = !files.length; $('export-files').replaceChildren();
  for (const file of files) {
    const url = safeOutputUrl(file); if (!url) continue;
    const link = make('a', 'export-file'); link.href = url; link.download = file.name || '';
    link.append(make('span', '', file.name), make('small', '', file.bytes ? `${bytes(file.bytes)} ↧` : 'Download ↧'));
    $('export-files').append(link);
  }
}

async function startJob(kind, url, payload = {}) {
  if (!state.project) return false;
  if (state.activeJob || state.pendingJob) { toast('A local task is already starting or running. Finish or cancel it first.'); return false; }
  if (state.upload) { toast('Let the current import finish before starting a local task.'); return false; }
  const project = {id: state.project.id, revision: state.project.revision, title: state.project.title};
  state.pendingJob = project; state.navigationRequest += 1;
  $('export-project').disabled = true; $('transcribe-project').disabled = true; $('prepare-playback').disabled = true;
  try {
    const result = await api(url, {method: 'POST', body: payload});
    state.activeJob = {id: result.job_id, kind, project_id: project.id, revision: project.revision, title: project.title, failures: 0, payload};
    $('job-panel').hidden = false; $('job-title').textContent = jobTitle(kind); $('job-message').textContent = 'Starting on this device…';
    $('job-progress').removeAttribute('value'); $('cancel-job').disabled = false;
    $('export-project').disabled = true; renderRuntime(); renderCuts(); renderMode();
    pollJob(); return true;
  } catch (error) { notify(friendlyError(error), true); return false; }
  finally { state.pendingJob = null; renderRuntime(); renderMode(); if (state.project) $('export-project').disabled = !state.project.ranges?.length || Boolean(state.activeJob || state.pendingJob); }
}
function jobTitle(kind) { return {transcribe: 'Transcribing on your device', export: 'Rendering your export', preview: 'Rendering the join preview', playback: 'Preparing playback on your device'}[kind] || 'Working locally'; }
async function pollJob() {
  const task = state.activeJob; if (!task) return;
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(task.id)}`);
    if (state.activeJob !== task) return;
    task.failures = 0;
    $('job-title').textContent = jobTitle(task.kind); $('job-message').textContent = job.message || (job.status === 'queued' ? 'Waiting for the local worker…' : 'Working locally. Your source stays intact.');
    if (job.progress !== undefined && job.progress !== null) $('job-progress').value = Math.min(100, Math.max(0, Number(job.progress) <= 1 ? Number(job.progress) * 100 : Number(job.progress)));
    else $('job-progress').removeAttribute('value');
    if (!terminalJobs.has(job.status)) { state.jobTimer = setTimeout(pollJob, 1000); return; }
    state.activeJob = null; $('job-panel').hidden = true;
    const previewButton = $('dialog-fields').querySelector('.dialog-extra-actions button');
    if (previewButton) { previewButton.disabled = false; previewButton.textContent = '▶ Render proposed join'; }
    if (job.status === 'complete') {
      try {
        const request = state.navigationRequest;
        const result = await api(projectUrl('', task.project_id));
        const project = result.project || result;
        if (state.project?.id === task.project_id && request === state.navigationRequest) {
          setProject(project);
          if (task.kind === 'preview') showJoinResult(job.result, task);
          else toast(task.kind === 'transcribe' ? 'Transcript ready. Click any word to listen.' : task.kind === 'playback' ? 'Playback copy ready. Press Play to listen; your source is unchanged.' : 'Your exports are ready to save.');
        } else {
          rememberProject(project); renderProjects();
          toast(`${jobTitle(task.kind)} finished for “${project.title || task.title || 'your project'}”. Open that project to review the result.`);
        }
      } catch (error) { notify(`The local task completed, but the project could not be refreshed. ${friendlyError(error)}`, true); }
    } else notify(job.error?.message || job.error || job.message || (job.status === 'interrupted' ? 'The task was interrupted. Your project is safe. Start the task again to continue.' : job.status === 'cancelled' ? 'Local task cancelled. Your saved edits are intact.' : 'The local task failed. Review the message and retry.'), job.status === 'failed');
    renderProject();
  } catch (error) {
    if (state.activeJob !== task) return;
    task.failures += 1;
    $('job-message').textContent = `${friendlyError(error)} Retrying task status…`;
    if (task.failures < 12) state.jobTimer = setTimeout(pollJob, Math.min(10000, task.failures * 1500));
    else {
      state.activeJob = null; $('job-panel').hidden = true;
      notify('The local task status could not be recovered. Your saved project is intact. Restart the editor and reopen this project before retrying.', true); renderProject();
    }
  }
}
async function previewCut(cut, override = {}) { return startJob('preview', projectUrl('/preview'), {cut_id: cut.id, ...override}); }
function showJoinResult(result, task) {
  const value = result || {};
  const name = value.filename || value.name || value.file?.name || value.preview?.name;
  let url = name ? projectUrl(`/files/${encodeURIComponent(name)}`) : value.url || value.file?.url || value.preview?.url;
  if (typeof url !== 'string' || !url.startsWith(projectUrl('/files/'))) { notify('The join rendered, but its playable output was not returned. Check the project export files.', true); return; }
  player.pause(); $('join-player').src = url; $('join-player').load(); $('join-preview').hidden = false;
  const inline = $('boundary-join');
  if ($('edit-dialog').open && inline && inline.dataset.cutId === String(task.payload?.cut_id)) {
    const video = make('video'); video.controls = true; video.playsInline = true; video.preload = 'metadata'; video.src = url;
    video.addEventListener('play', () => {
      const draft = state.boundaryDrafts.get(task.payload.cut_id);
      if (draft) draft.previewed = `${Number(task.payload.start)}:${Number(task.payload.end)}`;
      const inputs = $('dialog-fields').querySelectorAll('input');
      if (draft && inputs.length >= 2) $('dialog-submit').disabled = draft.previewed !== `${Number(inputs[0].value)}:${Number(inputs[1].value)}`;
    });
    inline.replaceChildren(video, make('p', '', 'Proposed cut. Play to audition, then apply the boundaries.')); inline.hidden = false;
    const button = $('dialog-fields').querySelector('.dialog-extra-actions button'); if (button) { button.disabled = false; button.textContent = '▶ Render proposed join'; }
  }
  if (task.revision !== state.project.revision) notify('This join preview was rendered from an earlier edit. Render it again to review the current boundaries.');
  $('join-preview').scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

function uploadFile(file, portable = false) {
  if (!file) return;
  if (state.editing || state.upload) { toast('Let the current save or import finish before opening another file.'); return; }
  if (!state.token) { notify('The local editor is not connected. Reload the page after starting the app.', true); return; }
  if (state.activeJob || state.pendingJob) { toast('Finish or cancel the current local task before importing another project.'); return; }
  if (!canReplaceProject()) { $('media-input').value = ''; $('project-input').value = ''; return; }
  $('import-media').disabled = true; $('open-project').disabled = true;
  const original = $('import-media').textContent;
  $('import-media').textContent = 'Importing…';
  notify(`Importing ${file.name} into your local workspace. Your file is not sent to a remote service.`);
  const request = new XMLHttpRequest();
  state.navigationRequest += 1;
  state.upload = request; $('cancel-import').hidden = false;
  request.open('POST', portable ? '/api/projects/open' : `/api/projects/import?filename=${encodeURIComponent(file.name)}`);
  request.setRequestHeader('X-MTE-Token', state.token); request.setRequestHeader('Content-Type', 'application/octet-stream');
  request.upload.addEventListener('progress', (event) => { if (event.lengthComputable) $('import-media').textContent = `Importing ${Math.round(event.loaded / event.total * 100)}%`; });
  const reset = () => { state.upload = null; $('cancel-import').hidden = true; $('import-media').disabled = false; $('open-project').disabled = false; $('import-media').textContent = original; $('media-input').value = ''; $('project-input').value = ''; };
  request.addEventListener('load', () => {
    reset();
    let data;
    try { data = JSON.parse(request.responseText); } catch { notify('The local editor returned an unreadable import response.', true); return; }
    if (request.status >= 200 && request.status < 300) {
      if (setProject(data.project || data)) { $('notice').hidden = true; toast(portable ? 'Project reopened. Your source and edits are here.' : 'Media imported. Start local transcription when you are ready.'); }
    }
    else notify(data.message || data.error || `Import failed (${request.status}).`, true);
  });
  request.addEventListener('error', () => { reset(); notify('The local connection was interrupted during import. Start the editor and retry the original file.', true); });
  request.addEventListener('abort', () => { reset(); notify('Import cancelled.'); });
  request.send(file);
}

$('dismiss-notice').addEventListener('click', () => { $('notice').hidden = true; });
$('cancel-import').addEventListener('click', () => state.upload?.abort());
$('import-media').addEventListener('click', () => $('media-input').click());
$('open-project').addEventListener('click', () => {
  dialog({title: 'Open a project', description: 'Continue a project saved on this device, or open a portable .mhte project with its media and edits.', build() {
    const list = make('div', 'project-picker');
    for (const p of state.projects) {
      const button = make('button', 'project-button'); button.type = 'button';
      const copy = make('span', 'project-copy'); copy.append(make('strong', '', p.title || 'Untitled project'), make('small', '', `${time(p.duration)} · ${p.word_count || 0} words`));
      button.append(make('span', 'project-symbol', '▤'), copy);
      button.addEventListener('click', async () => { closeDialog(); try { await openProject(p.id); } catch (error) { notify(friendlyError(error), true); } }); list.append(button);
    }
    if (!state.projects.length) list.append(make('p', 'picker-empty', 'No projects saved here yet.'));
    const open = make('button', 'button subtle', 'Open a .mhte file'); open.type = 'button'; open.addEventListener('click', () => { closeDialog(); $('project-input').click(); });
    $('dialog-fields').append(list, open);
  }});
});
$('media-input').addEventListener('change', (event) => uploadFile(event.target.files[0]));
$('project-input').addEventListener('change', (event) => uploadFile(event.target.files[0], true));
$('drop-zone').addEventListener('click', () => $('media-input').click());
$('drop-zone').addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); $('media-input').click(); } });
for (const name of ['dragenter', 'dragover']) $('drop-zone').addEventListener(name, (event) => { event.preventDefault(); $('drop-zone').classList.add('drag-over'); });
for (const name of ['dragleave', 'drop']) $('drop-zone').addEventListener(name, (event) => { event.preventDefault(); $('drop-zone').classList.remove('drag-over'); });
$('drop-zone').addEventListener('drop', (event) => { const file = event.dataTransfer.files[0]; uploadFile(file, file?.name.toLowerCase().endsWith('.mhte')); });
window.addEventListener('dragover', (event) => event.preventDefault());
window.addEventListener('drop', (event) => event.preventDefault());
$('cut-selection').addEventListener('click', cutSelection); $('restore-selection').addEventListener('click', restoreSelection);
$('undo-edit').addEventListener('click', () => edit('undo', {}, 'Edit undone.')); $('redo-edit').addEventListener('click', () => edit('redo', {}, 'Edit redone.'));
$('correct-text').addEventListener('click', correctDialog); $('speaker-settings').addEventListener('click', speakerDialog);
$('assign-speaker').addEventListener('change', (event) => { if (event.target.value) edit('assign_speaker', {word_ids: [...state.selected], speaker: event.target.value}, 'Speaker assigned to the selected words.'); });
$('rename-project').addEventListener('click', () => {
  let input;
  dialog({title: 'Name this project', description: 'Give your local project a name you will recognize.', submit: 'Save name', build() { input = field('Project name', {value: state.project.title}); }, onSubmit: () => edit('rename', {title: input.value.trim()}, 'Project renamed.')});
});
$('play-pause').addEventListener('click', () => player.paused ? playMedia() : player.pause());
$('prepare-playback').addEventListener('click', () => startJob('playback', projectUrl('/prepare-playback')));
$('seek-range').addEventListener('input', (event) => seekSource(Number(event.target.value)));
$('mode-edit').addEventListener('click', () => { state.mode = 'edit'; renderMode(); updatePlayback(); });
$('mode-source').addEventListener('click', () => { state.mode = 'source'; renderMode(); updatePlayback(); });
$('toggle-captions').addEventListener('click', () => { state.captions = !state.captions; $('toggle-captions').setAttribute('aria-pressed', state.captions ? 'true' : 'false'); $('toggle-captions').setAttribute('aria-label', state.captions ? 'Hide captions' : 'Show captions'); updatePlayback(); });
$('transcribe-project').addEventListener('click', () => startJob('transcribe', projectUrl('/transcribe')));
$('export-project').addEventListener('click', () => {
  if (state.dirtyCaptions.size) { notify('Save your caption changes before exporting. Unsaved caption drafts are marked in the Captions tab.'); switchTab('captions'); return; }
  startJob('export', projectUrl('/export'));
});
$('cancel-job').addEventListener('click', async () => {
  if (!state.activeJob) return;
  $('cancel-job').disabled = true;
  try { await api(`/api/jobs/${encodeURIComponent(state.activeJob.id)}/cancel`, {method: 'POST', body: {}}); $('job-message').textContent = 'Cancelling the local task…'; }
  catch (error) { notify(friendlyError(error), true); $('cancel-job').disabled = false; }
});
$('close-join-preview').addEventListener('click', () => { $('join-player').pause(); $('join-preview').hidden = true; });
$('join-player').addEventListener('play', () => player.pause());
$('transcript-tab').addEventListener('click', () => switchTab('transcript')); $('captions-tab').addEventListener('click', () => switchTab('captions'));
for (const id of ['transcript-tab', 'captions-tab']) $(id).addEventListener('keydown', (event) => { if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') { event.preventDefault(); const tab = id === 'transcript-tab' ? 'captions' : 'transcript'; switchTab(tab); $(`${tab}-tab`).focus(); } });
$('close-dialog').addEventListener('click', closeDialog); $('dialog-cancel').addEventListener('click', closeDialog);
$('edit-dialog').addEventListener('click', (event) => { if (event.target === $('edit-dialog')) { const rect = $('edit-dialog').getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeDialog(); } });
$('edit-dialog').addEventListener('cancel', () => { for (const video of $('dialog-fields').querySelectorAll('video')) video.pause(); state.dialogSubmit = null; });
$('keyboard-help').addEventListener('click', () => dialog({title: 'Make room for the story', description: 'Shortcuts work outside text fields. Transcript corrections and caption edits keep normal text editing shortcuts.', build() {
  const list = make('div', 'shortcuts-list');
  for (const [label, shortcut] of [['Play / pause', 'Space'], ['Select a word range', 'Shift + click'], ['Extend word selection', 'Shift + ← / →'], ['Cut selected media', 'Delete / Backspace'], ['Correct selected text', 'C'], ['Restore selected media', 'R'], ['Undo media or text edit', 'Ctrl / ⌘ + Z'], ['Redo', 'Ctrl / ⌘ + Shift + Z'], ['Clear selection', 'Esc']]) list.append(make('span', '', label), make('kbd', '', shortcut));
  $('dialog-fields').append(list);
}}));
document.addEventListener('keydown', (event) => {
  if (!state.project || isTyping(event.target) || $('edit-dialog').open ||
      (event.target instanceof Element && event.target.closest('video[controls],audio[controls]'))) return;
  const mod = event.ctrlKey || event.metaKey;
  if (mod && event.key.toLowerCase() === 'z') { event.preventDefault(); if (event.shiftKey ? state.project.history?.can_redo : state.project.history?.can_undo) edit(event.shiftKey ? 'redo' : 'undo'); return; }
  if (mod && event.key.toLowerCase() === 'y') { event.preventDefault(); if (state.project.history?.can_redo) edit('redo'); return; }
  if (mod && event.key.toLowerCase() === 'a' && event.target.closest('#transcript')) { event.preventDefault(); state.selected = new Set(state.project.words.map((w) => w.id)); state.anchor = state.project.words[0]?.id ?? null; renderSelection(); return; }
  if (event.key === 'Escape') { state.selected.clear(); state.anchor = null; renderSelection(); return; }
  if (event.key === ' ' && (event.target.closest('.word') || (!(event.target instanceof HTMLButtonElement) && !(event.target instanceof HTMLAnchorElement)))) { event.preventDefault(); player.paused ? playMedia() : player.pause(); return; }
  if (mod || event.altKey) return;
  if ((event.key === 'Backspace' || event.key === 'Delete') && state.selected.size) { event.preventDefault(); cutSelection(); }
  if (event.key.toLowerCase() === 'c' && state.selected.size) { event.preventDefault(); correctDialog(); }
  if (event.key.toLowerCase() === 'r' && state.selected.size) { event.preventDefault(); restoreSelection(); }
});
window.addEventListener('beforeunload', (event) => { if (state.dirtyCaptions.size || state.editing) { event.preventDefault(); event.returnValue = ''; } });
bootstrap();
