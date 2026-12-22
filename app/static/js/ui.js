import { marked } from '../vendor/marked.js';

export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.classList.add('icon');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', '#i-' + name);
  svg.append(use);
  return svg;
}

let toastTimer;
export function toast(message) {
  const node = document.querySelector('#toast');
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 4500);
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast('已复制'); }
  catch { toast('复制失败，请手动选择文本复制。'); }
}

export function markdown(node, text) {
  if (!globalThis.DOMPurify) { node.textContent = text; return; }
  node.innerHTML = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: true }), {
    USE_PROFILES: { html: true }, FORBID_TAGS: ['img', 'video', 'audio', 'iframe', 'form', 'input',
      'button', 'style', 'script', 'svg', 'math', 'link', 'meta'], FORBID_ATTR: ['style', 'id'],
  });
  node.querySelectorAll('a').forEach((link) => {
    try {
      const target = new URL(link.getAttribute('href') || '', location.origin);
      if (!['https:', 'http:'].includes(target.protocol)) link.removeAttribute('href');
      else { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
    } catch { link.removeAttribute('href'); }
  });
  const languages = new Set(['javascript', 'js', 'python', 'java', 'sql', 'json', 'bash', 'shell',
    'html', 'xml', 'css', 'plaintext', 'text', 'c', 'cpp', 'yaml', 'markdown']);
  node.querySelectorAll('pre > code').forEach((code) => {
    const original = code.textContent;
    const language = [...code.classList].find((name) => name.startsWith('language-'))?.slice(9);
    if (!language || !languages.has(language)) code.className = 'language-plaintext';
    try { globalThis.hljs?.highlightElement(code); } catch { /* 未支持语言保持纯文本。 */ }
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'copy-code'; button.textContent = '复制代码';
    button.addEventListener('click', () => copyText(original));
    code.parentElement.append(button);
  });
}

export function updateContent(root, message) {
  const body = root.querySelector('.message-body');
  root.setAttribute('aria-busy', String(Boolean(message.pending)));
  if (message.pending && !message.content) {
    body.replaceChildren();
    const typing = document.createElement('div'); typing.className = 'typing';
    typing.setAttribute('aria-label', '正在生成回答');
    for (let i = 0; i < 3; i++) typing.append(document.createElement('span'));
    body.append(typing);
  } else if (message.role === 'user') body.textContent = message.content;
  else markdown(body, message.content || '');
}

export function setReferences(root, references = []) {
  const old = root.querySelector('.references');
  const expanded = old?.open || false;
  old?.remove();
  if (!references.length) return;
  const details = document.createElement('details'); details.className = 'references'; details.open = expanded;
  const summary = document.createElement('summary'); summary.textContent = `参考资料 · ${references.length}`;
  const list = document.createElement('div'); list.className = 'reference-list';
  references.forEach((reference, i) => {
    const item = document.createElement('div'); item.className = 'reference';
    const heading = document.createElement('div'); heading.className = 'reference-heading'; heading.append(icon('file'));
    const label = document.createElement('span');
    const filename = String(reference.source || '课程资料').split(/[\\/]/).pop();
    const page = reference.page_start > 0 ? ` · 第 ${reference.page_start} 页` : '';
    label.textContent = `[${reference.index || i + 1}] ${filename}${page}`;
    heading.append(label); item.append(heading);
    if (reference.snippet) { const snippet = document.createElement('p'); snippet.textContent = reference.snippet; item.append(snippet); }
    list.append(item);
  });
  details.append(summary, list);
  root.querySelector('.message-main').insertBefore(details, root.querySelector('.message-actions'));
}

export function setMessageStatus(root, message, retry) {
  const actions = root.querySelector('.message-actions');
  actions.replaceChildren();
  if (message.role !== 'assistant' || message.pending) return;
  if (message.content) {
    const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'message-copy';
    copy.setAttribute('aria-label', '复制回答'); copy.append(icon('copy'), document.createTextNode('复制'));
    copy.addEventListener('click', () => copyText(message.content)); actions.append(copy);
  }
  const status = message.status;
  if (message.error || ['interrupted', 'error', 'pending'].includes(status)) {
    const note = document.createElement('span'); note.className = 'message-note' + (message.error ? ' error' : '');
    note.textContent = message.error || (status === 'interrupted' ? '已停止生成' : '上次回答未完成');
    actions.append(note);
    if (retry) { const button = document.createElement('button'); button.type = 'button'; button.className = 'retry-message';
      button.textContent = '重新发送'; button.addEventListener('click', retry); actions.append(button); }
  }
}

export function createMessage(message, retry) {
  const root = document.createElement('article'); root.className = 'message ' + (message.role === 'user' ? 'user' : 'assistant');
  const avatar = document.createElement('div'); avatar.className = 'message-avatar'; avatar.setAttribute('aria-hidden', 'true');
  if (message.role === 'user') avatar.textContent = '我'; else avatar.append(icon('mark'));
  const main = document.createElement('div'); main.className = 'message-main';
  const meta = document.createElement('div'); meta.className = 'message-meta';
  const label = document.createElement('strong'); label.textContent = message.role === 'user' ? '你' : 'Smart-Learn';
  const time = document.createElement('time'); const date = new Date(message.created_at || Date.now());
  time.dateTime = date.toISOString(); time.textContent = date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  meta.append(label, time);
  const body = document.createElement('div'); body.className = 'message-body' + (message.role === 'assistant' ? ' markdown' : '');
  const actions = document.createElement('div'); actions.className = 'message-actions';
  main.append(meta, body, actions); root.append(avatar, main);
  updateContent(root, message); setReferences(root, message.references); setMessageStatus(root, message, retry);
  return root;
}

export function confirmAction(title, description, action = '确认删除') {
  const dialog = document.querySelector('#confirm-dialog');
  if (dialog.open) return Promise.resolve(false);
  document.querySelector('#confirm-title').textContent = title;
  document.querySelector('#confirm-description').textContent = description;
  document.querySelector('#confirm-submit').textContent = action;
  dialog.returnValue = 'cancel';
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
    dialog.showModal();
  });
}
