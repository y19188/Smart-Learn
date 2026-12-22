"""后端业务与接口测试：存储/上游替身，不调用付费模型。"""
import asyncio
import copy
import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient
from app.core.keyword import KeywordIndexError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.config import Settings
from app.core.backend import Backend
from app.core.errors import ServiceError, missing_session
from app.core.greeting import identify
from app.core.rag import RAGService, build_prompt
from app.main import create_app


class Cache:
    def __init__(self):
        self.client = self
        self.data = {}
        self.down = False

    def check(self):
        if self.down:
            raise RedisConnectionError('offline')

    async def ping(self):
        self.check()
        return True

    async def get_json(self, key):
        self.check()
        value = self.data.get(key)
        return json.loads(value) if value is not None else None

    async def set_json(self, key, value, ttl):
        self.check()
        self.data[key] = json.dumps(value)

    async def delete(self, *keys):
        self.check()
        for key in keys:
            self.data.pop(key, None)

    async def set(self, key, value, nx=False, ex=None):
        self.check()
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def eval(self, script, count, key, *args):
        self.check()
        if 'INCR' in script:
            self.data[key] = self.data.get(key, 0) + 1
            return self.data[key]
        if count == 2:
            second_key = args[0]
            if 'v.client_id~=' in script:
                raw = self.data.get(key)
                entry = json.loads(raw) if raw else None
                if not entry or entry['client_id'] != args[1] or entry.get('closing'):
                    return 0
                self.data[second_key] = 'true'
                return 1
            if second_key in self.data:
                return 1
            raw = self.data.get(key)
            if raw:
                entry = json.loads(raw)
                entry['closing'] = True
                self.data[key] = json.dumps(entry)
            return 0
        if self.data.get(key) == args[0]:
            self.data.pop(key, None)
        return 1


class MemoryRepository:
    def __init__(self):
        self.rows = {}
        self.turns = []
        self.subject_rows = [{'code': 'ai', 'name': '人工智能', 'enabled': True},
                             {'code': 'java', 'name': 'Java', 'enabled': False}]

    async def create(self, client_id, title='新会话', session_id=None):
        sid = session_id or str(uuid4())
        if sid not in self.rows:
            self.rows[sid] = dict(id=sid, client_id=client_id, title=title or '新会话',
                context_version=0, created_at=datetime.utcnow(), updated_at=datetime.utcnow())
        return await self.owned(sid, client_id)

    async def owned(self, session_id, client_id):
        row = self.rows.get(session_id)
        if row is None or row['client_id'] != client_id:
            raise missing_session()
        return row

    async def ensure(self, session_id, client_id):
        return await self.create(client_id, session_id=session_id)

    async def sessions(self, client_id, limit, cursor):
        rows = [row for row in self.rows.values() if row['client_id'] == client_id]
        return {'items': rows[:limit], 'has_more': False, 'next_cursor': None}

    async def subjects(self):
        return copy.deepcopy(self.subject_rows)

    async def history(self, session_id, count):
        values = []
        for turn in self.turns:
            if turn['session_id'] == session_id and turn['intent'] == 'qa' and turn.get('status') in ('ok', 'interrupted'):
                values.extend([{'role': 'user', 'content': turn['question']},
                               {'role': 'assistant', 'content': turn['answer']}])
        return values[-count:]

    async def start_turn(self, session_id, question, intent, subjects):
        mid = len(self.turns) + 1
        self.turns.append(dict(message_id=mid, session_id=session_id, question=question,
                              intent=intent, subjects=subjects, status='pending'))
        self.rows[session_id]['context_version'] += 1
        return mid

    async def finish_turn(self, session_id, message_id, answer, refs, status, latency_ms, usage):
        row = next(row for row in self.turns if row['message_id'] == message_id)
        row.update(answer=answer, references=refs, status=status, usage=usage)
        self.rows[session_id]['context_version'] += 1

    async def messages(self, session_id, client_id, limit, before_id=None):
        await self.owned(session_id, client_id)
        items = [item for item in self.turns if item['session_id'] == session_id]
        return {'items': items[-limit:], 'has_more': False, 'next_before_id': None}

    async def clear(self, session_id, client_id):
        row = await self.owned(session_id, client_id)
        before = len(self.turns)
        self.turns = [item for item in self.turns if item['session_id'] != session_id]
        row['context_version'] += 1
        return (before - len(self.turns)) * 2

    async def delete(self, session_id, client_id):
        await self.clear(session_id, client_id)
        self.rows.pop(session_id)


def fixture(settings=None):
    settings = settings or Settings(llm={'api_key': 'offline-test'})
    repo = MemoryRepository()
    cache = Cache()
    llm = SimpleNamespace(complete=AsyncMock(return_value={'answer': '答案[1]',
        'usage': {'prompt_tokens': 10, 'completion_tokens': 3}}), rewrite=AsyncMock(return_value='独立问题'))

    async def stream_events(messages):
        yield {'content': '答'}
        yield {'content': '案[1]'}
        yield {'usage': {'prompt_tokens': 10, 'completion_tokens': 3}}
    llm.stream_events = stream_events
    retrieval = SimpleNamespace(query=AsyncMock(return_value=[dict(parent_id='p1', text='测试知识',
        source='ai_data/test.pdf', subject='ai', score=.8, page_start=2, page_end=2)]))
    retrieval.index = SimpleNamespace(stats=AsyncMock(return_value={
        'method': 'keyword', 'chunks': 99, 'files': 2, 'parents': 52}))
    clients = SimpleNamespace(redis=cache, llm=llm, mysql=SimpleNamespace(ping=AsyncMock(return_value=True)))
    rag = RAGService(settings, retrieval, llm)
    return Backend(settings, clients, repo, rag), retrieval


class APITests(unittest.TestCase):
    def setUp(self):
        self.backend, self.retrieval = fixture()
        self.context = TestClient(create_app(Settings(), backend=self.backend))
        self.client = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        self.owner = str(uuid4())
        self.headers = {'X-Client-Id': self.owner}

    def create_session(self):
        response = self.client.post('/api/sessions', headers=self.headers)
        self.assertEqual(response.status_code, 201)
        return response.json()['data']['session_id']

    def test_health_does_not_need_client_header(self):
        self.assertEqual(self.client.get('/api/health').status_code, 200)
        response = self.client.get('/api/health/ready')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['components']['keyword_index']['chunks'], 99)

    def test_missing_or_invalid_client_is_rejected(self):
        for headers in ({}, {'X-Client-Id': 'invalid'}):
            response = self.client.get('/api/sessions', headers=headers)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()['code'], 40001)

    def test_session_crud_and_ownership(self):
        sid = self.create_session()
        response = self.client.get('/api/sessions', headers=self.headers)
        self.assertEqual(len(response.json()['data']['items']), 1)
        outsider = {'X-Client-Id': str(uuid4())}
        for method, path in [('get', f'/api/sessions/{sid}/messages'),
                             ('delete', f'/api/sessions/{sid}/messages'),
                             ('delete', f'/api/sessions/{sid}')]:
            response = getattr(self.client, method)(path, headers=outsider)
            self.assertEqual(response.status_code, 404)
        response = self.client.delete(f'/api/sessions/{sid}', headers=self.headers)
        self.assertTrue(response.json()['data']['deleted'])
        self.assertEqual(self.client.get(f'/api/sessions/{sid}/messages', headers=self.headers).status_code, 404)

    def test_greeting_persisted_without_model_or_retrieval(self):
        sid = self.create_session()
        response = self.client.post('/api/chat', headers=self.headers,
            json={'session_id': sid, 'question': '你好！', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['intent'], 'greeting')
        self.assertEqual(self.backend.repo.turns[0]['status'], 'ok')
        self.backend.clients.llm.complete.assert_not_awaited()
        self.retrieval.query.assert_not_awaited()

    def test_rag_answer_references_usage_and_clear(self):
        sid = self.create_session()
        response = self.client.post('/api/chat', headers=self.headers,
            json={'session_id': sid, 'question': '你好，什么是 Transformer？', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['answer'], '答案[1]')
        self.assertEqual(data['references'][0]['index'], 1)
        self.assertEqual(data['usage']['completion_tokens'], 3)
        self.assertEqual(self.retrieval.query.call_args.args[0], '什么是 Transformer？')
        cleared = self.client.delete(f'/api/sessions/{sid}/messages', headers=self.headers)
        self.assertEqual(cleared.json()['data']['deleted'], 2)
        self.assertEqual(self.client.get(f'/api/sessions/{sid}/messages', headers=self.headers).json()['data']['items'], [])

    def test_no_documents_still_calls_model_for_instant_answer(self):
        self.retrieval.query.return_value = []
        response = self.client.post('/api/chat', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '解释二分查找', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        self.backend.clients.llm.complete.assert_awaited_once()
        data = response.json()['data']
        self.assertEqual(data['answer'], '答案[1]')
        self.assertEqual(data['references'], [])
        system = self.backend.clients.llm.complete.call_args.args[0][0]['content']
        self.assertIn('本次没有检索到参考资料', system)
        self.assertIn('不得使用引用编号', system)

    def test_completed_answer_remains_in_redis_context_until_clear(self):
        sid = self.create_session()
        response = self.client.post('/api/chat', headers=self.headers,
            json={'session_id': sid, 'question': '什么是人工智能？', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        key = f'qa:ctx:{sid}'
        cached = json.loads(self.backend.clients.redis.data[key])
        self.assertEqual(cached['version'], self.backend.repo.rows[sid]['context_version'])
        self.assertEqual(cached['items'], [{'role': 'user', 'content': '什么是人工智能？'},
                                          {'role': 'assistant', 'content': '答案[1]'}])
        response = self.client.delete(f'/api/sessions/{sid}/messages', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(key, self.backend.clients.redis.data)

    def test_no_documents_still_generates_streamed_answer(self):
        self.retrieval.query.return_value = []
        response = self.client.post('/api/chat/stream', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '解释二分查找', 'subjects': ['ai']})
        self.assertIn('event: delta', response.text)
        self.assertIn('event: done', response.text)
        self.assertNotIn('暂未找到明确答案', response.text)
        self.assertEqual(self.backend.repo.turns[-1]['answer'], '答案[1]')

    def test_lazy_create_checks_owner(self):
        sid = str(uuid4())
        payload = {'session_id': sid, 'question': '你好', 'subjects': ['ai']}
        self.assertEqual(self.client.post('/api/chat', headers=self.headers, json=payload).status_code, 200)
        response = self.client.post('/api/chat', headers={'X-Client-Id': str(uuid4())}, json=payload)
        self.assertEqual(response.status_code, 404)

    def test_invalid_question_and_subjects_do_not_call_upstream(self):
        for values, code in [({'question': ' '}, 40001), ({'question': 'x' * 2001}, 40001),
                             ({'question': 'AI', 'subjects': ['java']}, 40002),
                             ({'question': 'AI', 'subjects': ['bad']}, 40002)]:
            response = self.client.post('/api/chat', headers=self.headers,
                json={'session_id': str(uuid4()), **values})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()['code'], code)
        self.backend.clients.llm.complete.assert_not_awaited()

    def test_trace_and_size_limit(self):
        response = self.client.get('/api/subjects', headers={**self.headers, 'X-Request-Id': 'test_trace_123'})
        self.assertEqual(response.headers['X-Request-Id'], 'test_trace_123')
        self.assertEqual(response.json()['request_id'], 'test_trace_123')
        response = self.client.post('/api/chat', headers=self.headers, content='a' * 70000)
        self.assertEqual(response.status_code, 413)

    def test_unexpected_errors_are_sanitized_and_traced(self):
        service, _ = fixture()
        service.repo.subjects = AsyncMock(side_effect=RuntimeError('sensitive connection details'))
        with TestClient(create_app(Settings(), backend=service), raise_server_exceptions=False) as client:
            response = client.get('/api/subjects', headers={**self.headers, 'X-Request-Id': 'error_trace_123'})
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.json()['code'], 50000)
            self.assertEqual(response.headers['X-Request-Id'], 'error_trace_123')
            self.assertNotIn('sensitive', response.text)

    def test_rate_limit(self):
        self.backend.settings.app.rate_limit_per_minute = 1
        payload = {'session_id': str(uuid4()), 'question': '你好', 'subjects': ['ai']}
        self.assertEqual(self.client.post('/api/chat', headers=self.headers, json=payload).status_code, 200)
        response = self.client.post('/api/chat', headers=self.headers, json=payload)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()['code'], 42901)

    def test_sse_contract_and_persistence(self):
        response = self.client.post('/api/chat/stream', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '什么是人工智能？', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/event-stream', response.headers['content-type'])
        self.assertEqual(response.headers['x-accel-buffering'], 'no')
        events = [block for block in response.text.split('\n\n') if block]
        self.assertTrue(events[0].startswith('event: meta'))
        self.assertTrue(events[-1].startswith('event: done'))
        self.assertEqual(self.backend.repo.turns[-1]['answer'], '答案[1]')
        self.assertEqual(self.backend.repo.turns[-1]['status'], 'ok')
        self.assertEqual(self.backend.streams, {})

    def test_stream_error_event_and_error_persistence(self):
        self.backend.rag.prepare = AsyncMock(side_effect=RuntimeError('secret upstream error'))
        response = self.client.post('/api/chat/stream', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '人工智能', 'subjects': ['ai']})
        self.assertIn('event: error', response.text)
        self.assertNotIn('secret', response.text)
        self.assertEqual(self.backend.repo.turns[-1]['status'], 'error')

    def test_empty_model_answer_is_not_reported_as_success(self):
        self.backend.clients.llm.complete.return_value = {'answer': '', 'usage': {}}
        response = self.client.post('/api/chat', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '什么是人工智能', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.backend.repo.turns[-1]['status'], 'error')

    def test_empty_model_stream_emits_error(self):
        async def no_content(messages):
            yield {'usage': {'completion_tokens': 20}}
        self.backend.clients.llm.stream_events = no_content
        response = self.client.post('/api/chat/stream', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '人工智能', 'subjects': ['ai']})
        self.assertIn('event: error', response.text)
        self.assertNotIn('event: done', response.text)
        self.assertEqual(self.backend.repo.turns[-1]['status'], 'error')

    def test_redis_failure_keeps_core_chat_available(self):
        self.backend.clients.redis.down = True
        response = self.client.post('/api/chat', headers=self.headers,
            json={'session_id': str(uuid4()), 'question': '你好', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get('/api/health/ready').status_code, 200)


class BusinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_greeting_mixed_and_english_word_boundary(self):
        self.assertEqual(identify('hello！')[0], 'greeting')
        self.assertEqual(identify('你好，如何学习 Python？'), ('qa', '如何学习 Python？'))
        self.assertEqual(identify('history 是什么？')[1], 'history 是什么？')

    async def test_context_cache_version_prevents_stale_history(self):
        service, _ = fixture()
        session = await service.repo.create(str(uuid4()))
        key = f'qa:ctx:{session["id"]}'
        await service.cache_set(key, {'version': -1, 'items': [{'role': 'user', 'content': '过期上下文'}]}, 1800)
        self.assertEqual(await service.context(session), [])

    async def test_no_hit_prepares_general_knowledge_generation(self):
        service, retrieval = fixture()
        retrieval.query.return_value = []
        result = await service.rag.prepare('资料中没有的问题', [], ['ai'], ['人工智能'])
        self.assertIsNone(result['answer'])
        self.assertEqual(result['references'], [])
        self.assertIn('本次没有检索到参考资料', result['messages'][0]['content'])
        self.assertIn('通用知识', result['messages'][0]['content'])
        service.clients.llm.complete.assert_not_awaited()

    async def test_low_score_rejected(self):
        service, retrieval = fixture()
        retrieval.query.return_value[0]['score'] = 0
        result = await service.rag.prepare('问题', [], ['ai'], ['人工智能'])
        self.assertIsNone(result['answer'])
        self.assertEqual(result['references'], [])

    async def test_keyword_index_down_returns_general_advice_notice(self):
        service, retrieval = fixture()
        retrieval.query.side_effect = KeywordIndexError('down')
        result = await service.rag.prepare('什么是人工智能', [], ['ai'], ['人工智能'])
        self.assertIn('通用知识', result['notice'])
        self.assertIsNone(result['answer'])
        self.assertEqual(result['references'], [])

    async def test_rewrite_fallback_uses_original_question(self):
        service, retrieval = fixture(Settings())
        service.clients.llm.rewrite.side_effect = TimeoutError()
        retrieval.query.return_value *= 2
        result = await service.rag.prepare('它呢？', [{'role': 'user', 'content': '人工智能'}], ['ai'], ['人工智能'])
        self.assertEqual(retrieval.query.call_args.args[0], '它呢？')
        self.assertIsNone(result['answer'])
        self.assertTrue(result['references'])

    async def test_rewrite_does_not_replace_original_generation_question(self):
        service, retrieval = fixture()
        result = await service.rag.prepare('那它和 Agent 的区别呢？',
            [{'role': 'assistant', 'content': '以前只能根据参考资料回答，资料不包含 Agent。'}], ['ai'], ['人工智能'])
        self.assertEqual(retrieval.query.call_args.args[0], '独立问题')
        self.assertEqual(result['messages'][-1]['content'], '那它和 Agent 的区别呢？')
        system = result['messages'][0]['content']
        self.assertIn('不要沿用', system)
        self.assertIn('不得猜测金额', system)
        self.assertNotIn('只依据参考资料回答', system)

    async def test_prompt_budget_and_escaping(self):
        hits = [dict(source='x"<tag>', text='资料' * 3000) for _ in range(3)]
        messages, kept = build_prompt('问题' * 900,
            [{'role': 'assistant', 'content': '历史' * 3000}] * 12, hits, ['人工智能'])
        self.assertLessEqual(sum(len(item['content'].encode()) + 32 for item in messages), 8000)
        self.assertNotIn('source="x"<tag>', messages[0]['content'])
        self.assertLessEqual(len(kept), 3)

    async def test_same_session_cannot_run_concurrently(self):
        service, _ = fixture()
        sid = str(uuid4())
        async with service.guard(sid):
            with self.assertRaises(ServiceError):
                async with service.guard(sid):
                    pass
        self.assertEqual(service.locks, {})

    async def test_stop_ownership_partial_persistence_and_release(self):
        service, _ = fixture()
        waiting = asyncio.Event()
        async def stream_events(messages):
            yield {'content': '已生成的部分'}
            await waiting.wait()
        service.clients.llm.stream_events = stream_events
        owner, sid = str(uuid4()), str(uuid4())
        guard = service.guard(sid)
        await guard.__aenter__()
        run = await service.begin(sid, owner, '什么是人工智能', ['ai'], 'stream_test', True)
        request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
        stream = service.stream(run, request, guard)
        self.assertIn('event: meta', await anext(stream))
        self.assertIn('已生成的部分', await anext(stream))
        with self.assertRaises(ServiceError):
            await service.stop('stream_test', str(uuid4()))
        await service.stop('stream_test', owner)
        self.assertIn('"status": "interrupted"', await anext(stream))
        await stream.aclose()
        self.assertEqual(service.repo.turns[-1]['answer'], '已生成的部分')
        self.assertEqual(service.repo.turns[-1]['status'], 'interrupted')
        cached = await service.cache_get(f'qa:ctx:{sid}')
        self.assertEqual(cached['items'][-1]['content'], '已生成的部分')
        self.assertEqual(service.streams, {})
        self.assertEqual(service.locks, {})

    async def test_disconnect_saves_partial_answer(self):
        service, _ = fixture()
        owner, sid = str(uuid4()), str(uuid4())
        guard = service.guard(sid)
        await guard.__aenter__()
        run = await service.begin(sid, owner, '人工智能', ['ai'], 'disconnect_test', True)
        request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
        stream = service.stream(run, request, guard)
        await anext(stream)
        await anext(stream)
        request.is_disconnected.return_value = True
        with self.assertRaises(StopAsyncIteration):
            await anext(stream)
        self.assertEqual(service.repo.turns[-1]['status'], 'interrupted')
        self.assertEqual(service.repo.turns[-1]['answer'], '答')

    async def test_duplicate_active_trace_does_not_replace_stream_owner(self):
        service, _ = fixture()
        owner = str(uuid4())
        first = await service.begin(str(uuid4()), owner, '你好', ['ai'], 'duplicate', True)
        with self.assertRaises(ServiceError):
            await service.begin(str(uuid4()), str(uuid4()), '你好', ['ai'], 'duplicate', True)
        self.assertEqual(service.streams['duplicate']['client_id'], owner)
        await service.finish(first, 'interrupted')
        await service.cleanup_stream(first)

    async def test_accepted_stop_wins_against_queued_completion(self):
        service, _ = fixture()
        owner, sid = str(uuid4()), str(uuid4())
        run = await service.begin(sid, owner, '你好', ['ai'], 'completion_race', True)
        await service.stop(run['request_id'], owner)
        self.assertTrue(await service.claim_completion(run))
        await service.finish(run, 'interrupted')
        await service.cleanup_stream(run)

    async def test_already_claimed_completion_rejects_stop(self):
        service, _ = fixture()
        owner, sid = str(uuid4()), str(uuid4())
        run = await service.begin(sid, owner, '你好', ['ai'], 'completed_race', True)
        self.assertFalse(await service.claim_completion(run))
        with self.assertRaises(ServiceError):
            await service.stop(run['request_id'], owner)
        await service.finish(run, 'ok')
        await service.cleanup_stream(run)
