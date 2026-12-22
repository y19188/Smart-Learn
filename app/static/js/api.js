const CLIENT_KEY = 'edu-rag.clientId';
let memoryClientId;

export class ApiError extends Error {
  constructor(message, status = 0, code = 0) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export function readPreference(key, fallback = null) {
  try { return globalThis.localStorage?.getItem(key) ?? fallback; }
  catch { return fallback; }
}

export function savePreference(key, value) {
  try { globalThis.localStorage?.setItem(key, value); } catch { /* 当前页面仍可使用。 */ }
}

export function getClientId() {
  if (memoryClientId) return memoryClientId;
  const saved = readPreference(CLIENT_KEY);
  memoryClientId = saved && /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i.test(saved)
    ? saved : globalThis.crypto.randomUUID();
  savePreference(CLIENT_KEY, memoryClientId);
  return memoryClientId;
}

export function newRequestId() {
  return 'req_' + globalThis.crypto.randomUUID().replaceAll('-', '');
}

export function requestHeaders(requestId = newRequestId()) {
  return { 'Content-Type': 'application/json', 'X-Client-Id': getClientId(), 'X-Request-Id': requestId };
}

export async function responseError(response) {
  let message = `服务请求失败（${response.status}）`;
  let code = 0;
  try {
    const body = await response.json();
    if (typeof body.message === 'string') message = body.message;
    else if (typeof body.detail === 'string') message = body.detail;
    code = body.code || 0;
  } catch { /* 网关返回的非 JSON 错误只展示 HTTP 状态。 */ }
  return new ApiError(message, response.status, code);
}

export async function request(path, { method = 'GET', body, signal, requestId } = {}) {
  let response;
  try {
    response = await fetch(path, { method, headers: requestHeaders(requestId),
      body: body === undefined ? undefined : JSON.stringify(body), signal });
  } catch (error) {
    if (error.name === 'AbortError' || signal?.aborted) throw error;
    throw new ApiError('连接失败，请检查网络或稍后重试。');
  }
  if (!response.ok) throw await responseError(response);
  const result = await response.json();
  if (result.code !== undefined && result.code !== 0) throw new ApiError(result.message, response.status, result.code);
  return Object.hasOwn(result, 'data') ? result.data : result;
}

function params(values) {
  const result = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value !== null && value !== undefined) result.set(key, value); });
  return result.toString();
}

export const api = {
  subjects: () => request('/api/subjects'),
  sessions: (cursor = null) => request('/api/sessions?' + params({ limit: 20, cursor })),
  createSession: () => request('/api/sessions', { method: 'POST', body: { title: '新会话' } }),
  messages: (id, beforeId = null, signal) => request(`/api/sessions/${encodeURIComponent(id)}/messages?` +
    params({ limit: 20, before_id: beforeId }), { signal }),
  clear: (id) => request(`/api/sessions/${encodeURIComponent(id)}/messages`, { method: 'DELETE' }),
  deleteSession: (id) => request(`/api/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  chat: (body, signal, requestId) => request('/api/chat', { method: 'POST', body, signal, requestId }),
  stop: (id) => request(`/api/chat/stream/${encodeURIComponent(id)}/stop`,
    { method: 'POST', signal: AbortSignal.timeout(3000) }),
  health: () => request('/api/health/ready', { signal: AbortSignal.timeout(5000) }),
};
