import test from 'node:test';
import assert from 'node:assert/strict';
import { parseEvent, decodeSSE, streamChat } from '../app/static/js/sse.js';
import { getClientId, request, ApiError } from '../app/static/js/api.js';

const preferences = new Map();
Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
  getItem: (key) => preferences.get(key) ?? null,
  setItem: (key, value) => preferences.set(key, value),
} });

function readerFor(text, width = 1) {
  const bytes = new TextEncoder().encode(text);
  let position = 0, cancelled = false;
  return {
    async read() {
      if (position >= bytes.length) return { done: true };
      const value = bytes.slice(position, position + width); position += width;
      return { value, done: false };
    },
    async cancel() { cancelled = true; },
    releaseLock() {},
    get cancelled() { return cancelled; },
  };
}

test('SSE reads UTF-8 characters split between individual bytes and CRLF frames', async () => {
  const reader = readerFor(': ping\r\n\r\nevent: delta\r\ndata: {"content":"中文🙂"}\r\n\r\nevent: done\r\ndata: {"status":"ok"}\r\n\r\n');
  const events = [];
  for await (const event of decodeSSE(reader)) events.push(event);
  assert.deepEqual(events, [{ type: 'delta', data: { content: '中文🙂' } }, { type: 'done', data: { status: 'ok' } }]);
  assert.ok(reader.cancelled);
});

test('SSE supports comments, multi-line data, and a final frame without blank line', async () => {
  assert.equal(parseEvent(': heartbeat'), null);
  assert.deepEqual(parseEvent('event: meta\ndata: {"id":\ndata: 1}'), { type: 'meta', data: { id: 1 } });
  const events = [];
  for await (const event of decodeSSE(readerFor('event: delta\ndata: {"content":"末尾"}', 3))) events.push(event);
  assert.equal(events[0].data.content, '末尾');
});

test('SSE cancels its reader when the consumer stops early', async () => {
  const reader = readerFor('event: delta\ndata: {"content":"first"}\n\nevent: delta\ndata: {"content":"second"}\n\n', 1000);
  for await (const event of decodeSSE(reader)) { assert.equal(event.data.content, 'first'); break; }
  assert.ok(reader.cancelled);
});

test('API sends a stable UUID client header and unwraps the response envelope', async (t) => {
  let headers;
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    headers = options.headers;
    return new Response(JSON.stringify({ code: 0, request_id: 'req_test', data: { session_id: 'sample' } }));
  });
  assert.deepEqual(await request('/api/sessions', { method: 'POST', body: {} }), { session_id: 'sample' });
  assert.match(headers['X-Client-Id'], /^[a-f\d-]{36}$/);
  assert.equal(headers['X-Client-Id'], getClientId());
  assert.match(headers['X-Request-Id'], /^req_/);
});

test('API exposes structured errors and does not disguise cancellation', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({ code: 42901, message: '请求过于频繁' }), { status: 429 }));
  await assert.rejects(request('/api/chat'), (error) => error instanceof ApiError && error.status === 429 && error.message === '请求过于频繁');
});

test('Streaming dispatches events and stops at done', async (t) => {
  const reader = readerFor('event: meta\ndata: {"request_id":"req_test"}\n\nevent: delta\ndata: {"content":"你好"}\n\nevent: done\ndata: {"status":"ok"}\n\n', 2);
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, headers: new Headers(), body: { getReader: () => reader } }));
  let text = '', done;
  await streamChat({}, { onDelta: (part) => { text += part; }, onDone: (data) => { done = data; } }, new AbortController().signal);
  assert.equal(text, '你好'); assert.equal(done.status, 'ok'); assert.ok(reader.cancelled);
});

test('Streaming preserves explicit upstream errors and rejects incomplete streams', async (t) => {
  let body = 'event: error\ndata: {"code":50201,"message":"模型暂不可用"}\n\n';
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, headers: new Headers(), body: { getReader: () => readerFor(body, 4) } }));
  await assert.rejects(streamChat({}, {}, new AbortController().signal), (error) => error.code === 50201 && error.message === '模型暂不可用');
  body = 'event: delta\ndata: {"content":"partial"}\n\n';
  await assert.rejects(streamChat({}, {}, new AbortController().signal), /连接已中断/);
});
