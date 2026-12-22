"""后端应用服务：鉴权、缓存、限流、流式停止及问答持久化。"""
import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import uuid4

import anyio
from openai import APIError, APITimeoutError
from redis.exceptions import RedisError

from app.core.errors import ServiceError
from app.core.greeting import identify

logger = logging.getLogger(__name__)


def upstream_error(exc):
    if isinstance(exc, APITimeoutError) or isinstance(exc, TimeoutError):
        return ServiceError(504, 50401, '模型响应超时，请稍后重试')
    if isinstance(exc, APIError):
        return ServiceError(502, 50201, '模型调用失败，请检查模型、密钥、配额或稍后重试')
    if isinstance(exc, ServiceError):
        return exc
    return ServiceError(500, 50000, '服务处理失败，请稍后重试')


class Backend:
    def __init__(self, settings, clients, repository, rag):
        self.settings, self.clients, self.repo, self.rag = settings, clients, repository, rag
        self.locks = {}
        self.streams = {}

    async def cache_get(self, key):
        try:
            return await self.clients.redis.get_json(key)
        except (RedisError, TimeoutError, ValueError):
            logger.warning('redis_read_fallback')
            return None

    async def cache_set(self, key, value, ttl):
        try:
            await self.clients.redis.set_json(key, value, ttl)
        except (RedisError, TimeoutError):
            logger.warning('redis_write_fallback')

    async def invalidate(self, session_id):
        try:
            await self.clients.redis.delete(f'qa:ctx:{session_id}')
        except (RedisError, TimeoutError):
            logger.warning('redis_delete_fallback')

    async def refresh_context(self, session_id, client_id):
        """数据库提交后回填最新上下文；缓存失败不影响已持久化的回答。"""
        await self.invalidate(session_id)
        try:
            session = await self.repo.owned(session_id, client_id)
            items = await self.repo.history(session_id, self.settings.app.history_turns * 2)
        except Exception as exc:
            logger.warning('context_refresh_failed type=%s', type(exc).__name__)
            return
        await self.cache_set(f'qa:ctx:{session_id}',
            {'version': session['context_version'], 'items': items}, 1800)

    async def subjects(self):
        rows = await self.cache_get('qa:subjects')
        if rows is None:
            rows = [dict(row, enabled=bool(row['enabled'])) for row in await self.repo.subjects()
                    if row['code'] in self.settings.app.valid_sources]
            await self.cache_set('qa:subjects', rows, 60)
        return rows

    async def validate_subjects(self, subjects):
        rows = [row for row in await self.subjects() if row['enabled']]
        allowed = {row['code']: row['name'] for row in rows}
        selected = list(dict.fromkeys(subjects or allowed.keys()))
        if not selected or not set(selected) <= allowed.keys():
            raise ServiceError(400, 40002, '学科不存在或已停用')
        return selected, [allowed[code] for code in selected]

    async def rate_limit(self, client_id):
        key = f'qa:rate:{client_id}:{datetime.now(timezone.utc):%Y%m%d%H%M}'
        script = "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],70) end; return n"
        try:
            count = await self.clients.redis.client.eval(script, 1, key)
        except (RedisError, TimeoutError):
            logger.warning('rate_limit_fallback')
            return
        if count > self.settings.app.rate_limit_per_minute:
            raise ServiceError(429, 42901, '请求过于频繁，请稍后重试')

    @asynccontextmanager
    async def guard(self, session_id):
        lock = self.locks.setdefault(session_id, asyncio.Lock())
        if lock.locked():
            raise ServiceError(409, 40901, '该会话正在处理请求，请稍后重试')
        await lock.acquire()
        token = uuid4().hex
        distributed = False
        key = f'qa:lock:{session_id}'
        try:
            try:
                distributed = await self.clients.redis.client.set(key, token, nx=True, ex=180)
                if not distributed:
                    raise ServiceError(409, 40901, '该会话正在处理请求，请稍后重试')
            except (RedisError, TimeoutError):
                logger.warning('session_lock_local_fallback')
            yield
        finally:
            with anyio.CancelScope(shield=True):
                if distributed:
                    try:
                        await self.clients.redis.client.eval(
                            "if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) else return 0 end",
                            1, key, token)
                    except (RedisError, TimeoutError):
                        logger.warning('session_unlock_fallback')
                lock.release()
                if self.locks.get(session_id) is lock:
                    self.locks.pop(session_id, None)

    async def context(self, session):
        key = f'qa:ctx:{session["id"]}'
        cached = await self.cache_get(key)
        if isinstance(cached, dict) and cached.get('version') == session['context_version']:
            return cached['items']
        items = await self.repo.history(session['id'], self.settings.app.history_turns * 2)
        await self.cache_set(key, {'version': session['context_version'], 'items': items}, 1800)
        return items

    async def begin(self, session_id, client_id, question, subjects, request_id, streaming=False):
        selected, names = await self.validate_subjects(subjects)
        await self.rate_limit(client_id)
        session = await self.repo.ensure(session_id, client_id)
        context = await self.context(session)
        intent, _ = identify(question)
        if streaming:
            if request_id in self.streams:
                raise ServiceError(409, 40901, '该 request_id 已有正在处理的流式请求')
            try:
                registered = await self.clients.redis.client.set(f'qa:stream:{request_id}',
                    json.dumps({'client_id': client_id}), nx=True, ex=180)
                if not registered:
                    raise ServiceError(409, 40901, '该 request_id 已有正在处理的流式请求')
            except (RedisError, TimeoutError):
                logger.warning('stream_register_local_fallback')
            self.streams[request_id] = dict(client_id=client_id, stop=False)
        try:
            message_id = await self.repo.start_turn(session_id, question, intent, selected)
        except BaseException:
            if streaming:
                with anyio.CancelScope(shield=True):
                    await self.cleanup_stream({'request_id': request_id})
            raise
        run = dict(session_id=session_id, client_id=client_id, question=question, subjects=selected,
                   names=names, history=context, message_id=message_id, request_id=request_id,
                   started=time.monotonic(), parts=[], usage={}, references=[], intent=intent, finished=False)
        return run

    async def finish(self, run, status):
        if run['finished']:
            return
        elapsed = int((time.monotonic() - run['started']) * 1000)
        await self.repo.finish_turn(run['session_id'], run['message_id'], ''.join(run['parts']),
                                   run['references'], status, elapsed, run['usage'])
        run['finished'] = True
        await self.refresh_context(run['session_id'], run['client_id'])
        logger.info('chat_completed request_id=%s status=%s latency_ms=%s', run['request_id'], status, elapsed)

    async def prepare(self, run):
        result = await self.rag.prepare(run['question'], run['history'], run['subjects'], run['names'])
        run.update(references=result['references'], intent=result['intent'])
        return result

    async def chat(self, session_id, client_id, question, subjects, request_id):
        async with self.guard(session_id):
            run = await self.begin(session_id, client_id, question, subjects, request_id)
            try:
                async with asyncio.timeout(120):
                    result = await self.prepare(run)
                    if result['answer'] is not None:
                        run['parts'].append(result['answer'])
                    else:
                        generated = await self.clients.llm.complete(result['messages'])
                        if not generated['answer'].strip():
                            raise ServiceError(502, 50201, '模型未返回正文，请调整模型配置或稍后重试')
                        run['parts'].append((result['notice'] or '') + generated['answer'])
                        run['usage'] = generated['usage']
                await self.finish(run, 'ok')
            except BaseException as exc:
                with anyio.CancelScope(shield=True):
                    await self.finish(run, 'interrupted' if run['parts'] else 'error')
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise upstream_error(exc) from exc
            return dict(session_id=session_id, message_id=run['message_id'], answer=''.join(run['parts']),
                intent=run['intent'], references=run['references'], usage=run['usage'],
                latency_ms=int((time.monotonic() - run['started']) * 1000))

    async def stop(self, request_id, client_id):
        entry = self.streams.get(request_id) or await self.cache_get(f'qa:stream:{request_id}')
        if not entry or entry['client_id'] != client_id or entry.get('closing'):
            raise ServiceError(404, 40401, '流式请求不存在或不属于当前客户端')
        try:
            accepted = await self.clients.redis.client.eval(
                "local raw=redis.call('GET',KEYS[1]); if not raw then return 0 end; "
                "local v=cjson.decode(raw); if v.client_id~=ARGV[1] or v.closing then return 0 end; "
                "redis.call('SET',KEYS[2],'true','EX',120); return 1", 2,
                f'qa:stream:{request_id}', f'qa:stop:{request_id}', client_id)
            if not accepted:
                raise ServiceError(404, 40401, '流式请求已结束')
        except (RedisError, TimeoutError):
            # Redis 离线时只允许停止本进程拥有的请求。
            if request_id not in self.streams:
                raise ServiceError(503, 50301, '停止服务暂不可用，请断开流式连接')
        if request_id in self.streams:
            self.streams[request_id]['stop'] = True
        return {'stopped': True}

    async def claim_completion(self, run):
        """与停止操作在 Redis 中原子排序，保证接受停止后不会返回正常完成。"""
        entry = self.streams.get(run['request_id'], {})
        entry['closing'] = True
        stopped = entry.get('stop', False)
        try:
            remote_stopped = await self.clients.redis.client.eval(
                "if redis.call('EXISTS',KEYS[2])==1 then return 1 end; "
                "local raw=redis.call('GET',KEYS[1]); if raw then local v=cjson.decode(raw); "
                "v.closing=true; redis.call('SET',KEYS[1],cjson.encode(v),'EX',180) end; return 0", 2,
                f'qa:stream:{run["request_id"]}', f'qa:stop:{run["request_id"]}')
            return stopped or bool(remote_stopped)
        except (RedisError, TimeoutError):
            return stopped

    async def stopped(self, run):
        return self.streams.get(run['request_id'], {}).get('stop', False) or bool(
            await self.cache_get(f'qa:stop:{run["request_id"]}'))

    async def cleanup_stream(self, run):
        self.streams.pop(run['request_id'], None)
        try:
            await self.clients.redis.delete(f'qa:stream:{run["request_id"]}', f'qa:stop:{run["request_id"]}')
        except (RedisError, TimeoutError):
            logger.warning('stream_cleanup_fallback')

    async def stream(self, run, request, guard):
        queue = asyncio.Queue(maxsize=16)

        async def produce():
            try:
                async with asyncio.timeout(120):
                    result = await self.prepare(run)
                    await queue.put(('meta', dict(request_id=run['request_id'], message_id=run['message_id'],
                        session_id=run['session_id'], references=run['references'])))
                    if result['notice']:
                        await queue.put(('notice', {'message': result['notice']}))
                    if result['answer'] is not None:
                        await queue.put(('delta', {'content': result['answer']}))
                    else:
                        has_content = False
                        if result['notice']:
                            await queue.put(('delta', {'content': result['notice']}))
                        async for chunk in self.clients.llm.stream_events(result['messages']):
                            if 'usage' in chunk:
                                run['usage'] = chunk['usage']
                            if chunk.get('content'):
                                has_content = has_content or bool(chunk['content'].strip())
                                await queue.put(('delta', {'content': chunk['content']}))
                        if not has_content:
                            raise ServiceError(502, 50201, '模型未返回正文，请调整模型配置或稍后重试')
                await queue.put(('complete', {}))
            except Exception as exc:
                await queue.put(('failure', upstream_error(exc)))

        def sse(event, data):
            return f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'

        producer = asyncio.create_task(produce())
        status = 'interrupted'
        first_token_ms = None
        last_heartbeat = time.monotonic()
        notified = False
        try:
            while True:
                if time.monotonic() - run['started'] > 125:
                    break
                if await request.is_disconnected():
                    break
                if await self.stopped(run):
                    break
                try:
                    event, data = await asyncio.wait_for(queue.get(), .25)
                except TimeoutError:
                    if first_token_ms is None and not notified and time.monotonic() - run['started'] >= 10:
                        notified = True
                        yield sse('notice', {'message': '正在生成回答，请稍候。'})
                    if time.monotonic() - last_heartbeat >= 15:
                        last_heartbeat = time.monotonic()
                        yield ': ping\n\n'
                    continue
                if event == 'failure':
                    status = 'interrupted' if run['parts'] else 'error'
                    await self.finish(run, status)
                    yield sse('error', {'code': data.code, 'message': data.message, 'request_id': run['request_id']})
                    return
                if event == 'complete':
                    status = 'interrupted' if await self.claim_completion(run) else 'ok'
                    break
                if event == 'delta':
                    if first_token_ms is None:
                        first_token_ms = int((time.monotonic() - run['started']) * 1000)
                    run['parts'].append(data['content'])
                yield sse(event, data)
            await self.finish(run, status)
            if not await request.is_disconnected():
                yield sse('done', dict(message_id=run['message_id'], status=status,
                    finish_reason='stop' if status == 'ok' else 'interrupted', usage=run['usage'],
                    latency_ms=int((time.monotonic() - run['started']) * 1000), first_token_ms=first_token_ms))
        finally:
            producer.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.gather(producer, return_exceptions=True)
                try:
                    await self.finish(run, status)
                finally:
                    try:
                        await self.cleanup_stream(run)
                    finally:
                        await guard.__aexit__(None, None, None)

    async def readiness(self):
        components = {}

        async def check(name, operation, timeout):
            started = time.monotonic()
            try:
                value = await asyncio.wait_for(operation(), timeout)
                components[name] = {'status': 'up', 'latency_ms': int((time.monotonic()-started)*1000)}
                if isinstance(value, dict):
                    components[name].update(value)
            except Exception:
                components[name] = {'status': 'down'}

        async def keyword_ready():
            stats = await self.rag.retrieval.index.stats()
            if stats['chunks'] == 0:
                raise RuntimeError('empty keyword index')
            return stats

        await asyncio.gather(check('mysql', self.clients.mysql.ping, 1),
                             check('redis', self.clients.redis.ping, .5), check('keyword_index', keyword_ready, 1))
        from urllib.parse import urlsplit
        url = urlsplit(self.settings.llm.dashscope_base_url)
        configured = bool(self.settings.llm.api_key.get_secret_value()) and url.scheme in ('https', 'http') and bool(url.netloc)
        components['llm'] = {'status': 'configured' if configured else 'down'}
        healthy = all(components[name]['status'] in ('up', 'configured') for name in ('mysql', 'keyword_index', 'llm'))
        return healthy, {'status': 'ok' if healthy else 'unavailable',
                         'checked_at': datetime.now(timezone.utc).isoformat(), 'components': components}
