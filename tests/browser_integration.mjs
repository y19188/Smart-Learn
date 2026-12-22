// 使用已安装的 Chrome/Edge 运行真实浏览器测试；--live-model 会调用一次 DeepSeek。
import assert from 'node:assert/strict';
import { existsSync, mkdirSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';
import { chromium } from 'playwright-core';

const baseURL = process.env.TEST_BASE_URL || 'http://127.0.0.1:8001';
const executablePath = process.env.BROWSER_PATH || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find(existsSync);
if (!executablePath) throw new Error('请用 BROWSER_PATH 指定 Chrome 或 Edge 可执行文件');
mkdirSync('tmp', { recursive: true });
for (let attempt = 0; ; attempt++) {
  try { if ((await fetch(baseURL + '/')).ok) break; } catch {}
  if (attempt >= 30) throw new Error('测试服务未启动');
  await delay(1000);
}
const browser = await chromium.launch({ executablePath, headless: true });
const contexts = [];
const errors = [];

async function open(viewport = { width: 1440, height: 1000 }) {
  const context = await browser.newContext({ viewport, baseURL, locale: 'zh-CN' });
  contexts.push(context);
  const page = await context.newPage();
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto(baseURL);
  await page.waitForFunction(() => !document.querySelector('#new-session').disabled);
  await page.locator('#health-status.up').waitFor();
  return { page, context };
}

async function identity(page) {
  return page.evaluate(() => ({ owner: localStorage.getItem('edu-rag.clientId'),
    session: localStorage.getItem('edu-rag.sessionId') }));
}

async function finished(page, expected) {
  await page.waitForFunction((count) => {
    const rows = [...document.querySelectorAll('.message.assistant')];
    return rows.length === count && rows.at(-1).getAttribute('aria-busy') === 'false';
  }, expected, { timeout: 90000 });
}

async function send(page, question) {
  const expected = await page.locator('.message.assistant').count() + 1;
  await page.locator('#question').fill(question);
  await page.locator('#send-message').click();
  await finished(page, expected);
}

async function api(context, owner, method, path, data) {
  const response = await context.request.fetch(baseURL + path, { method,
    headers: { 'X-Client-Id': owner }, data });
  assert.ok(response.ok(), `${method} ${path}: ${response.status()} ${await response.text()}`);
  return (await response.json()).data;
}

try {
  const { page, context } = await open();
  assert.equal(await page.locator('.suggestion').count(), 4);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: 'tmp/ui-desktop.png', fullPage: true });
  assert.match(await page.title(), /Smart-Learn/);
  const initial = await page.locator('.suggestion').allTextContents();
  await page.locator('#shuffle').click();
  assert.notDeepEqual(await page.locator('.suggestion').allTextContents(), initial);
  await page.locator('#shuffle').click();
  await page.locator('#shuffle').click();
  assert.deepEqual(await page.locator('.suggestion').allTextContents(), initial);
  await page.locator('.suggestion').first().click();
  assert.equal(await page.locator('#question').inputValue(), '什么是大语言模型？');
  await send(page, '你好！');
  assert.ok(await page.locator('#chat-dock #question').isVisible());
  assert.match(await page.locator('.assistant .message-meta').first().innerText(), /Smart-Learn/);
  assert.match(await page.locator('.message.assistant .message-body').last().innerText(), /你好/);
  await page.reload();
  await page.waitForFunction(() => document.querySelectorAll('.message').length === 2);
  await page.locator('#question').fill('第一行');
  await page.locator('#question').press('Shift+Enter');
  await page.locator('#question').pressSequentially('第二行');
  assert.match(await page.locator('#question').inputValue(), /\n/);
  await page.locator('#question').dispatchEvent('keydown', { key: 'Enter', isComposing: true });
  assert.equal(await page.locator('.message').count(), 2);
  await page.locator('[data-mode="instant"]').click();
  await send(page, '谢谢');
  await page.reload();
  await page.waitForFunction(() => document.querySelectorAll('.message').length === 4);
  assert.equal(await page.locator('[data-mode="instant"]').getAttribute('aria-pressed'), 'true');
  await page.locator('#clear-history').click();
  await page.locator('#confirm-dialog button[value="cancel"]').click();
  assert.equal(await page.locator('.message').count(), 4);
  await page.locator('#clear-history').click();
  await page.locator('#confirm-submit').click();
  await page.waitForFunction(() => document.querySelectorAll('.message').length === 0);
  assert.ok(await page.locator('#welcome').isVisible());
  assert.ok(await page.locator('#welcome-input #question').isVisible());
  console.log('Real UI: send, SSE greeting, instant mode, reload history, keyboard, clear confirmation PASS');

  const first = await identity(page);
  await page.locator('#new-session').click();
  await page.waitForFunction((id) => localStorage.getItem('edu-rag.sessionId') !== id, first.session);
  await page.locator('.session-select').nth(1).click();
  await page.waitForFunction((id) => localStorage.getItem('edu-rag.sessionId') === id, first.session);
  await page.locator('#session-search').fill('不存在的会话名称');
  assert.match(await page.locator('.session-empty').innerText(), /没有匹配/);
  await page.locator('#session-search').fill('');
  const beforeDelete = await page.locator('.session-item').count();
  await page.locator('.session-item.active .session-delete').click();
  await page.locator('#confirm-submit').click();
  await page.waitForFunction((count) => document.querySelectorAll('.session-item').length === count - 1, beforeDelete);
  console.log('Real UI: session creation/switch/search/delete PASS');

  await page.locator('[data-mode="stream"]').click();
  await page.locator('[data-code="ai"]').click();
  await page.locator('[data-code="java"]').click();
  let submitted;
  const answer = '# 测试回答\n\n```python\nprint("hello")\n```\n\n<script>window.__xss=1</script><img src=x onerror="window.__xss=2">\n\n[危险链接](javascript:alert(1))';
  await page.route('**/api/chat/stream', async (route) => {
    submitted = route.request().postDataJSON();
    const references = [{ index: 1, source: 'ai_data/<img onerror=alert(1)>.pdf', page_start: 3, snippet: '<script>纯文本引用</script>' }];
    const events = [['meta', { request_id: 'req_fixture', references }], ['delta', { content: answer }], ['done', { status: 'ok' }]];
    await route.fulfill({ contentType: 'text/event-stream', body: events.map(([event, data]) =>
      `event: ${event}\r\ndata: ${JSON.stringify(data)}\r\n\r\n`).join('') });
  });
  await send(page, '请展示测试代码');
  assert.deepEqual(new Set(submitted.subjects), new Set(['ai', 'java']));
  assert.equal(await page.locator('.message.assistant script, .message.assistant img').count(), 0);
  assert.equal(await page.locator('a[href^="javascript:"]').count(), 0);
  assert.equal(await page.evaluate(() => window.__xss), undefined);
  assert.ok(await page.locator('code.hljs').count());
  await page.locator('.references summary').last().click();
  assert.match(await page.locator('.reference-heading').last().innerText(), /第 3 页/);
  assert.match(await page.locator('.reference').last().innerText(), /纯文本引用/);
  await page.screenshot({ path: 'tmp/ui-conversation.png', fullPage: true });
  await page.unroute('**/api/chat/stream');
  console.log('UI security: safe Markdown/code highlighting/references/XSS prevention/multi-subject payload PASS');

  await page.route('**/api/chat/stream', (route) => route.fulfill({ contentType: 'text/event-stream',
    body: 'event: error\ndata: {"code":50201,"message":"模型暂不可用"}\n\n' }));
  await send(page, '你好');
  assert.match(await page.locator('.message-note.error').last().innerText(), /模型暂不可用/);
  await page.unroute('**/api/chat/stream');
  const assistantCount = await page.locator('.message.assistant').count();
  await page.locator('.retry-message').last().click();
  await finished(page, assistantCount + 1);
  assert.match(await page.locator('.message.assistant .message-body').last().innerText(), /你好/);

  await page.evaluate(() => {
    const original = window.fetch.bind(window);
    const encoder = new TextEncoder();
    window.__restoreFetch = () => { window.fetch = original; };
    window.fetch = async (input, options) => {
      const url = String(input);
      if (url === '/api/chat/stream') {
        const body = new ReadableStream({ start(controller) {
          window.__streamController = controller;
          controller.enqueue(encoder.encode('event: meta\ndata: {"request_id":"req_stop_fixture","references":[]}\n\nevent: delta\ndata: {"content":"已经生成的部分答案"}\n\n'));
        } });
        return new Response(body, { headers: { 'Content-Type': 'text/event-stream', 'X-Request-Id': 'req_stop_fixture' } });
      }
      if (url === '/api/chat/stream/req_stop_fixture/stop') {
        window.__stopCalled = true;
        window.__streamController.enqueue(encoder.encode('event: done\ndata: {"status":"interrupted"}\n\n'));
        window.__streamController.close();
        return new Response('{"code":0,"data":{"stopped":true}}');
      }
      return original(input, options);
    };
  });
  const partialCount = await page.locator('.message.assistant').count() + 1;
  await page.locator('#question').fill('停止生成测试'); await page.locator('#send-message').click();
  await page.locator('.message.assistant .message-body').last().getByText('已经生成的部分答案').waitFor();
  await page.locator('#stop-generation').click(); await finished(page, partialCount);
  assert.equal(await page.evaluate(() => window.__stopCalled), true);
  assert.match(await page.locator('.message-note').last().innerText(), /已停止/);
  await page.evaluate(() => window.__restoreFetch());
  console.log('UI: upstream error/retry/stop control and partial output PASS');

  if (process.argv.includes('--live-model')) {
    await page.locator('[data-code=""]').click();
    await send(page, '什么是大语言模型？请简要解释。');
    const last = page.locator('.message.assistant').last();
    assert.ok((await last.locator('.message-body').innerText()).length > 10);
    assert.ok(await last.locator('.references').count());
    const id = await identity(page);
    const messages = await api(context, id.owner, 'GET', `/api/sessions/${id.session}/messages`);
    assert.equal(messages.items[0].role, 'assistant');
    assert.equal(messages.items[0].status, 'ok');
    assert.ok(messages.items[0].references.length);
    console.log('Real browser + keyword sources + DeepSeek SSE + MySQL persistence PASS');
  }
  await page.locator('#theme-toggle').click();
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark');
  assert.ok(await page.evaluate(() => {
    function luminance(value) {
      const rgb = value.match(/[\d.]+/g).slice(0, 3).map(Number).map((value) => {
        const channel = value / 255; return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
      });
      return .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
    }
    const foreground = luminance(getComputedStyle(document.querySelector('.message-body')).color);
    const background = luminance(getComputedStyle(document.querySelector('.workspace')).backgroundColor);
    return (Math.max(foreground, background) + .05) / (Math.min(foreground, background) + .05) >= 4.5;
  }));
  await page.screenshot({ path: 'tmp/ui-dark.png', fullPage: true });

  const mobile = await open({ width: 390, height: 844 });
  assert.ok(await mobile.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.equal(await mobile.page.locator('#sidebar').evaluate((node) => node.inert), true);
  assert.equal(await mobile.page.locator('#message-scroll').evaluate((node) => node.scrollTop), 0);
  assert.ok(await mobile.page.locator('.welcome-emblem').evaluate((node) =>
    node.getBoundingClientRect().top >= document.querySelector('.controls-bar').getBoundingClientRect().bottom));
  await mobile.page.screenshot({ path: 'tmp/ui-mobile.png', fullPage: true });
  await mobile.page.locator('#open-sidebar').click();
  assert.equal(await mobile.page.locator('#open-sidebar').getAttribute('aria-expanded'), 'true');
  await mobile.page.keyboard.press('Escape');
  assert.equal(await mobile.page.locator('#open-sidebar').getAttribute('aria-expanded'), 'false');
  console.log('Responsive desktop/mobile layout, drawer, dark mode PASS');

  const paging = await open();
  const id = await identity(paging.page);
  for (let i = 0; i < 12; i++) await api(paging.context, id.owner, 'POST', '/api/chat',
    { session_id: id.session, question: '你好', subjects: ['ai'] });
  await paging.page.reload();
  await paging.page.waitForFunction(() => document.querySelectorAll('.message').length === 20);
  await paging.page.locator('#load-history').click();
  await paging.page.waitForFunction(() => document.querySelectorAll('.message').length === 24);
  for (let i = 0; i < 21; i++) await api(paging.context, id.owner, 'POST', '/api/sessions', { title: '分页测试 ' + i });
  await paging.page.reload();
  await paging.page.waitForFunction(() => document.querySelectorAll('.session-item').length === 20);
  await paging.page.locator('#more-sessions').click();
  await paging.page.waitForFunction(() => document.querySelectorAll('.session-item').length === 22);
  console.log('Real database: older-message pagination and session pagination PASS');
  assert.deepEqual(errors, []);
  console.log('Browser integration: ALL PASS');
} finally {
  for (const context of contexts) {
    try {
      const pages = context.pages();
      if (pages.length) {
        const id = await identity(pages[0]);
        let cursor;
        const sessions = [];
        do {
          const result = await api(context, id.owner, 'GET', '/api/sessions?limit=100' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''));
          sessions.push(...result.items); cursor = result.next_cursor;
        } while (cursor);
        for (const session of sessions) await api(context, id.owner, 'DELETE', '/api/sessions/' + session.id);
      }
    } catch (error) { console.error('Test-session cleanup:', error.message); }
    await context.close();
  }
  await browser.close();
}
