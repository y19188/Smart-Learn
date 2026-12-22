import { api, newRequestId, readPreference, savePreference } from './api.js';
import { streamChat } from './sse.js';
import { icon, toast, createMessage, updateContent, setReferences, setMessageStatus, confirmAction } from './ui.js';

const $ = (id) => document.getElementById(id);
const state = {
  sessions: [], subjects: [], selected: new Set(), sessionId: null, messages: [],
  mode: readPreference('edu-rag.answerMode', 'stream') === 'instant' ? 'instant' : 'stream',
  active: null, initializing: true, loadingHistory: false, loadingOlder: false,
  hasOlder: false, beforeId: null, cursor: null, hasSessions: false,
  navigation: 0, listVersion: 0, historyController: null, follow: true, creating: false,
};
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const scroller = $('message-scroll');
let renderTimer;

function scrollBottom(smooth = false) {
  state.follow = true;
  scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? 'smooth' : 'instant' });
  $('scroll-bottom').hidden = true;
}

function showWelcome() {
  const chatting = state.messages.length > 0;
  const target = chatting ? $('chat-dock') : $('welcome-input');
  const composer = $('composer-area');
  if (composer.parentElement !== target) {
    const focused = document.activeElement === $('question');
    target.append(composer);
    if (focused) $('question').focus({ preventScroll: true });
  }
  $('question').placeholder = chatting ? '继续提问…' : '输入学习问题，或从下方挑一个话题…';
  $('welcome').hidden = chatting;
  $('clear-history').hidden = !chatting;
  $('messages').hidden = state.messages.length === 0;
  $('load-history').hidden = !state.hasOlder;
}

function updateComposer() {
  const busy = Boolean(state.active);
  const ready = !state.initializing && !state.loadingHistory && state.sessionId && state.subjects.length;
  $('send-message').disabled = busy || !ready || !$('question').value.trim();
  $('send-message').hidden = busy && state.active.mode === 'stream';
  $('send-message').setAttribute('aria-label', busy ? '正在回答' : '发送');
  $('send-message').classList.toggle('busy', busy);
  $('stop-generation').hidden = !busy || state.active.mode !== 'stream';
  $('stop-generation').disabled = Boolean(state.active?.stopping);
  $('stop-generation').lastElementChild.textContent = state.active?.stopping ? '正在停止' : '停止生成';
  $('clear-history').disabled = busy || !state.sessionId || !state.messages.length || state.loadingHistory;
  $('new-session').disabled = state.creating || state.initializing;
  document.querySelectorAll('[data-mode]').forEach((button) => {
    const active = button.dataset.mode === state.mode;
    button.classList.toggle('active', active); button.setAttribute('aria-pressed', String(active));
  });
}

function resizeInput() {
  const input = $('question');
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, matchMedia('(max-width:767px)').matches ? 130 : 180) + 'px';
  $('character-count').hidden = input.value.length < 1500;
  $('character-count').textContent = `${Array.from(input.value).length} / 2000`;
  $('input-error').hidden = true;
  updateComposer();
}

function renderSubjects() {
  const container = $('subjects'); container.replaceChildren();
  const all = [{ code: '', name: '全部' }, ...state.subjects];
  all.forEach((subject) => {
    const button = document.createElement('button'); button.type = 'button';
    button.className = 'subject-chip'; button.dataset.code = subject.code; button.textContent = subject.name;
    const active = subject.code ? state.selected.has(subject.code) : state.selected.size === 0;
    button.classList.toggle('active', active); button.setAttribute('aria-pressed', String(active));
    button.addEventListener('click', () => {
      if (!subject.code) state.selected.clear();
      else if (state.selected.has(subject.code)) state.selected.delete(subject.code);
      else state.selected.add(subject.code);
      if (state.selected.size === state.subjects.length) state.selected.clear();
      renderSubjects();
      [...container.children].find((item) => item.dataset.code === subject.code)?.focus();
    });
    container.append(button);
  });
}

function renderSessions() {
  const list = $('session-list'); list.replaceChildren();
  const search = $('session-search').value.trim().toLowerCase();
  const rows = state.sessions.filter((session) => session.title.toLowerCase().includes(search));
  $('session-count').textContent = state.sessions.length;
  for (const session of rows) {
    const item = document.createElement('div'); item.className = 'session-item';
    item.classList.toggle('active', session.id === state.sessionId);
    const select = document.createElement('button'); select.type = 'button'; select.className = 'session-select';
    select.setAttribute('aria-current', session.id === state.sessionId ? 'page' : 'false');
    select.title = session.title; select.append(icon('chat'));
    const title = document.createElement('span'); title.textContent = session.title; select.append(title);
    select.addEventListener('click', () => selectSession(session.id, session.title));
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'session-delete';
    remove.setAttribute('aria-label', `删除会话：${session.title}`); remove.append(icon('trash'));
    remove.addEventListener('click', () => deleteSession(session)); item.append(select, remove); list.append(item);
  }
  if (!rows.length) { const empty = document.createElement('div'); empty.className = 'session-empty';
    empty.textContent = search ? '没有匹配的会话' : '还没有会话，开始一次提问吧。'; list.append(empty); }
  $('more-sessions').hidden = !state.hasSessions;
}

async function refreshSessions() {
  const version = ++state.listVersion;
  const result = await api.sessions();
  if (version !== state.listVersion) return;
  state.sessions = result.items; state.cursor = result.next_cursor; state.hasSessions = result.has_more;
  const current = state.sessions.find((row) => row.id === state.sessionId);
  if (current) $('session-title').textContent = current.title;
  renderSessions();
}

function messageNode(message, question) {
  message.node = createMessage(message, question ? () => sendQuestion(question) : null);
  return message.node;
}

function renderHistory() {
  $('messages').replaceChildren();
  let question;
  for (const message of state.messages) {
    if (message.role === 'user') question = message.content;
    $('messages').append(messageNode(message, question));
  }
  showWelcome();
  if (state.messages.length) scrollBottom();
  else { scroller.scrollTop = 0; state.follow = true; $('scroll-bottom').hidden = true; }
}

async function selectSession(id, title) {
  const version = ++state.navigation;
  state.historyController?.abort();
  await stopTurn(true);
  if (version !== state.navigation) return;
  state.sessionId = id; savePreference('edu-rag.sessionId', id);
  state.messages = []; state.hasOlder = false; state.beforeId = null; state.loadingHistory = true;
  $('session-title').textContent = title || '新会话'; $('messages').replaceChildren();
  renderSessions(); showWelcome(); updateComposer(); setDrawer(false);
  const controller = new AbortController(); state.historyController = controller;
  try {
    const result = await api.messages(id, null, controller.signal);
    if (version !== state.navigation) return;
    state.messages = result.items.reverse(); state.hasOlder = result.has_more; state.beforeId = result.next_before_id;
    renderHistory();
  } catch (error) {
    if (error.name !== 'AbortError' && version === state.navigation) toast(error.message);
  } finally {
    if (version === state.navigation) { state.loadingHistory = false; updateComposer(); }
  }
}

async function newSession() {
  if (state.creating) return;
  state.creating = true; updateComposer();
  try {
    await stopTurn(true);
    const result = await api.createSession();
    state.sessions.unshift({ ...result, id: result.session_id });
    await selectSession(result.session_id, result.title);
    await refreshSessions(); $('question').focus();
  } catch (error) { toast(error.message); }
  finally { state.creating = false; updateComposer(); }
}

async function loadOlder() {
  if (!state.hasOlder || state.loadingOlder || state.loadingHistory) return;
  const id = state.sessionId, version = state.navigation;
  state.loadingOlder = true; $('load-history').disabled = true;
  try {
    const result = await api.messages(id, state.beforeId);
    if (version !== state.navigation) return;
    const oldHeight = scroller.scrollHeight, oldTop = scroller.scrollTop;
    const existing = new Set(state.messages.map((message) => message.id));
    const older = result.items.reverse().filter((message) => !existing.has(message.id));
    state.messages.unshift(...older);
    const fragment = document.createDocumentFragment(); let question;
    older.forEach((message) => { if (message.role === 'user') question = message.content;
      fragment.append(messageNode(message, question)); });
    $('messages').prepend(fragment);
    state.hasOlder = result.has_more; state.beforeId = result.next_before_id;
    $('load-history').hidden = !state.hasOlder;
    scroller.scrollTop = oldTop + scroller.scrollHeight - oldHeight;
  } catch (error) { if (version === state.navigation) toast(error.message); }
  finally { state.loadingOlder = false; $('load-history').disabled = false; }
}

function flushAnswer(turn) {
  clearTimeout(renderTimer); renderTimer = null;
  if (state.sessionId !== turn.sessionId) return;
  updateContent(turn.assistant.node, turn.assistant);
  if (state.follow) scrollBottom();
}

async function sendQuestion(override) {
  const question = (typeof override === 'string' ? override : $('question').value).trim();
  if (state.active || state.initializing || state.loadingHistory || !state.sessionId) return;
  if (!question) { $('question').focus(); return; }
  if (Array.from(question).length > 2000) {
    $('input-error').textContent = '问题最多输入 2000 个字符。'; $('input-error').hidden = false; return;
  }
  const user = { role: 'user', content: question, status: 'ok', created_at: new Date().toISOString() };
  const assistant = { role: 'assistant', content: '', pending: true, status: 'pending', references: [], created_at: user.created_at };
  const turn = { sessionId: state.sessionId, assistant, controller: new AbortController(), mode: state.mode,
    requestId: newRequestId(), stopping: false };
  turn.finished = new Promise((resolve) => { turn.resolve = resolve; });
  state.active = turn; state.messages.push(user, assistant);
  $('messages').append(messageNode(user), messageNode(assistant, question));
  showWelcome(); $('question').value = ''; resizeInput(); scrollBottom();
  const payload = { session_id: turn.sessionId, question,
    subjects: state.selected.size ? [...state.selected] : null };
  try {
    if (turn.mode === 'stream') {
      await streamChat(payload, {
        onStart: (id) => { if (id) turn.requestId = id; },
        onMeta: (data) => { turn.requestId = data.request_id; assistant.id = data.message_id;
          assistant.references = data.references || []; setReferences(assistant.node, assistant.references); },
        onDelta: (content) => { assistant.content += content;
          if (!renderTimer) renderTimer = setTimeout(() => flushAnswer(turn), 80); },
        onNotice: (message) => { if (message && !turn.stopping) toast(message); },
        onDone: (data) => { assistant.status = data.status || 'ok'; assistant.usage = data.usage; },
      }, turn.controller.signal, turn.requestId);
    } else {
      const result = await api.chat(payload, turn.controller.signal, turn.requestId);
      assistant.content = result.answer; assistant.references = result.references || [];
      assistant.id = result.message_id; assistant.status = 'ok';
    }
  } catch (error) {
    if (turn.controller.signal.aborted || error.name === 'AbortError') assistant.status = 'interrupted';
    else { assistant.status = assistant.content ? 'interrupted' : 'error'; assistant.error = error.message || '回答生成失败，请重试。'; }
  } finally {
    assistant.pending = false; flushAnswer(turn); setReferences(assistant.node, assistant.references);
    setMessageStatus(assistant.node, assistant, () => sendQuestion(question));
    if (state.active === turn) state.active = null;
    turn.resolve(); updateComposer();
    try { await refreshSessions(); } catch { /* 回答已经显示，列表可稍后刷新。 */ }
  }
}

async function stopTurn(silent = false) {
  const turn = state.active;
  if (!turn) return;
  if (turn.stopPromise) return turn.stopPromise;
  turn.stopPromise = (async () => {
    turn.stopping = true; updateComposer();
    if (turn.mode === 'stream') {
      try { await api.stop(turn.requestId); }
      catch (error) { if (!silent && error.status !== 404) toast('正在关闭连接，已生成的内容会保留。'); }
      await Promise.race([turn.finished, delay(1200)]);
    }
    if (state.active === turn) turn.controller.abort();
    await Promise.race([turn.finished, delay(1000)]);
  })();
  return turn.stopPromise;
}

async function clearHistory() {
  if (!state.sessionId || state.active) return;
  const id = state.sessionId;
  if (!await confirmAction('清除当前会话历史？', '此会话中的所有消息将被删除，清除后无法恢复。会话本身会保留。', '确认清除')) return;
  try {
    await api.clear(id);
    if (id === state.sessionId) { state.messages = []; state.hasOlder = false; state.beforeId = null;
      renderHistory(); updateComposer(); $('question').focus(); }
    toast('历史记录已清除');
  } catch (error) { toast(error.message); }
}

async function deleteSession(session) {
  if (!await confirmAction('删除这段会话？', `“${session.title}”及其中的所有消息将被删除，删除后无法恢复。`)) return;
  try {
    if (state.active?.sessionId === session.id) await stopTurn(true);
    await api.deleteSession(session.id);
    state.sessions = state.sessions.filter((item) => item.id !== session.id);
    if (state.sessionId === session.id) {
      if (state.sessions.length) await selectSession(state.sessions[0].id, state.sessions[0].title);
      else await newSession();
    }
    renderSessions(); toast('会话已删除');
  } catch (error) { toast(error.message); }
}

function setDrawer(open) {
  const mobile = matchMedia('(max-width:767px)').matches;
  document.body.classList.toggle('drawer-open', open && mobile);
  $('sidebar-backdrop').hidden = !open || !mobile;
  $('open-sidebar').setAttribute('aria-expanded', String(open && mobile));
  $('sidebar').inert = mobile && !open;
  if (open && mobile) $('close-sidebar').focus();
}

async function health() {
  try {
    const result = await api.health();
    $('health-status').className = 'health-status up'; $('health-status').lastElementChild.textContent = '服务正常';
    const files = result.components?.keyword_index?.files;
    $('library-info').textContent = typeof files === 'number' ? `${files} 份课程资料可检索` : '课程资料已连接';
  } catch {
    $('health-status').className = 'health-status down'; $('health-status').lastElementChild.textContent = '暂不可用';
    $('library-info').textContent = '资料库连接暂不可用';
  }
}

async function initialize() {
  state.initializing = true; $('initial-error').hidden = true; updateComposer();
  try {
    const [subjects, sessions] = await Promise.all([api.subjects(), api.sessions()]);
    state.subjects = subjects.filter((subject) => subject.enabled); renderSubjects();
    state.sessions = sessions.items; state.cursor = sessions.next_cursor; state.hasSessions = sessions.has_more;
    const saved = readPreference('edu-rag.sessionId');
    const selected = state.sessions.find((session) => session.id === saved) || state.sessions[0];
    if (selected) await selectSession(selected.id, selected.title); else await newSession();
    renderSessions();
  } catch (error) { $('initial-error').hidden = false; toast(error.message); }
  finally { state.initializing = false; updateComposer(); }
  health();
}

$('chat-form').addEventListener('submit', (event) => { event.preventDefault(); sendQuestion(); });
$('question').addEventListener('input', resizeInput);
$('question').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault(); sendQuestion();
  }
});
$('new-session').addEventListener('click', newSession);
$('session-search').addEventListener('input', renderSessions);
$('stop-generation').addEventListener('click', () => stopTurn());
$('clear-history').addEventListener('click', clearHistory);
$('load-history').addEventListener('click', loadOlder);
$('scroll-bottom').addEventListener('click', () => scrollBottom(true));
$('open-sidebar').addEventListener('click', () => setDrawer(true));
$('close-sidebar').addEventListener('click', () => { setDrawer(false); $('open-sidebar').focus(); });
$('sidebar-backdrop').addEventListener('click', () => setDrawer(false));
$('reconnect').addEventListener('click', initialize);
$('more-sessions').addEventListener('click', async () => {
  $('more-sessions').disabled = true;
  try {
    const result = await api.sessions(state.cursor); const ids = new Set(state.sessions.map((row) => row.id));
    state.sessions.push(...result.items.filter((row) => !ids.has(row.id)));
    state.cursor = result.next_cursor; state.hasSessions = result.has_more; renderSessions();
  } catch (error) { toast(error.message); }
  finally { $('more-sessions').disabled = false; }
});
document.querySelectorAll('[data-mode]').forEach((button) => button.addEventListener('click', () => {
  state.mode = button.dataset.mode; savePreference('edu-rag.answerMode', state.mode); updateComposer();
}));
const questionGroups = [
  ['什么是大语言模型？', 'Transformer 如何理解上下文？', '用 Python 实现二分查找', '零基础怎么开始学人工智能？'],
  ['进程和线程有什么区别？', '数据库索引为什么能加快查询？', '用 Java 写一个线程安全的单例', '软件测试入门要学哪些内容？'],
  ['什么是检索增强生成？', '向量检索与关键词检索有何区别？', '用 SQL 找出重复的记录', '如何系统学习 Linux 运维？'],
];
const questionTypes = [['bulb', '概念入门'], ['layers', '原理解析'], ['code', '代码实践'], ['route', '学习路线']];
let groupIndex = 0;
function showQuestions() {
  document.querySelector('.suggestions').replaceChildren(...questionGroups[groupIndex].map((question, i) => {
    const [name, label] = questionTypes[i];
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'suggestion ' + name;
    const badge = document.createElement('span');
    badge.className = 'suggestion-icon';
    badge.append(icon(name));
    const text = document.createElement('span');
    const category = document.createElement('small');
    category.textContent = label;
    text.append(category, question);
    button.append(badge, text, icon('arrow'));
    button.addEventListener('click', () => {
      $('question').value = question;
      resizeInput();
      $('question').focus();
    });
    return button;
  }));
}
showQuestions();
$('shuffle').addEventListener('click', () => {
  groupIndex = (groupIndex + 1) % questionGroups.length;
  showQuestions();
});
scroller.addEventListener('scroll', () => {
  state.follow = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  $('scroll-bottom').hidden = state.follow || state.messages.length === 0;
  if (scroller.scrollTop < 30 && state.hasOlder) loadOlder();
}, { passive: true });
document.addEventListener('keydown', (event) => {
  if ($('confirm-dialog').open) return;
  if (!document.body.classList.contains('drawer-open')) return;
  if (event.key === 'Escape') { setDrawer(false); $('open-sidebar').focus(); }
  if (event.key === 'Tab') {
    const buttons = [...$('sidebar').querySelectorAll('button,input')].filter((node) => !node.hidden && !node.disabled && node.getClientRects().length);
    const first = buttons[0], last = buttons.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  }
});
const themePreference = matchMedia('(prefers-color-scheme:dark)');
function applyTheme() {
  const saved = readPreference('edu-rag.theme');
  document.documentElement.dataset.theme = ['light', 'dark'].includes(saved) ? saved : (themePreference.matches ? 'dark' : 'light');
}
applyTheme();
themePreference.addEventListener('change', applyTheme);
$('theme-toggle').addEventListener('click', () => {
  const current = document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light');
  const next = current === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = next;
  savePreference('edu-rag.theme', next);
});
matchMedia('(max-width:767px)').addEventListener('change', () => setDrawer(false));
setDrawer(false); updateComposer(); initialize();
const healthTimer = setInterval(health, 30000);
window.addEventListener('pagehide', () => { clearInterval(healthTimer); state.active?.controller.abort(); });
