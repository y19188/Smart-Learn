import { ApiError, requestHeaders, responseError } from './api.js';

export function parseEvent(raw) {
  let type = 'message';
  const data = [];
  for (const line of raw.replaceAll('\r\n', '\n').replaceAll('\r', '\n').split('\n')) {
    if (!line || line.startsWith(':')) continue;
    const colon = line.indexOf(':');
    const name = colon < 0 ? line : line.slice(0, colon);
    const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
    if (name === 'event') type = value;
    if (name === 'data') data.push(value);
  }
  return data.length ? { type, data: JSON.parse(data.join('\n')) } : null;
}

export async function* decodeSSE(reader) {
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      let boundary;
      while ((boundary = /\r\n\r\n|\n\n|\r\r/.exec(buffer))) {
        const raw = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        const event = parseEvent(raw);
        if (event) yield event;
      }
      if (done) {
        if (buffer.trim()) {
          const event = parseEvent(buffer);
          if (event) yield event;
        }
        return;
      }
    }
  } finally {
    try { await reader.cancel(); } catch { /* 连接可能已关闭。 */ }
    reader.releaseLock?.();
  }
}

export async function streamChat(payload, handlers, signal, requestId) {
  let response;
  try {
    response = await fetch('/api/chat/stream', { method: 'POST', headers: requestHeaders(requestId),
      body: JSON.stringify(payload), signal });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError('连接失败，请检查网络或稍后重试。');
  }
  if (!response.ok) throw await responseError(response);
  if (!response.body) throw new ApiError('当前浏览器无法读取流式回答，请切换为即时回答。');
  handlers.onStart?.(response.headers.get('X-Request-Id'));
  let completed = false;
  for await (const event of decodeSSE(response.body.getReader())) {
    const data = event.data;
    if (event.type === 'meta') handlers.onMeta?.(data);
    else if (event.type === 'delta') handlers.onDelta?.(data.content || '');
    else if (event.type === 'notice') handlers.onNotice?.(data.message || '');
    else if (event.type === 'done') { completed = true; handlers.onDone?.(data); break; }
    else if (event.type === 'error') throw new ApiError(data.message || '回答生成失败，请稍后重试。', 0, data.code);
  }
  if (!completed && !signal?.aborted) throw new ApiError('回答连接已中断，已生成的内容仍会保留。');
}
