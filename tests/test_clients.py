"""离线测试：不需要数据库服务或真实 API Key，不产生模型费用。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from openai import AsyncOpenAI
from pydantic import ValidationError

from app.clients import create_clients
from app.config import Settings, load_settings
from app.core.llm import LLMClient
from app.db.mysql import MySQLClient
from app.db.redis import RedisClient


class ConfigTests(unittest.TestCase):
    def test_project_config_and_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = load_settings()
            self.assertEqual(settings.mysql.database, 'subjects_kg')
            self.assertEqual(settings.retrieval.method, 'keyword')
            self.assertEqual(settings.llm.model, 'deepseek-v4.1-flash-1017')
            self.assertEqual(settings.app.valid_sources, ['ai', 'java', 'test', 'ops', 'bigdata'])
        with patch.dict(os.environ, {'LLM_MODEL': 'qwen-plus', 'DASHSCOPE_API_KEY': 'test-secret',
                                    'MYSQL_PORT': '3307', 'RETRIEVAL_KEYWORD_MIN_SCORE': '0.5'}):
            settings = load_settings()
            self.assertEqual(settings.llm.model, 'qwen-plus')
            self.assertEqual(settings.mysql.port, 3307)
            self.assertEqual(settings.retrieval.keyword_min_score, 0.5)
            self.assertNotIn('test-secret', repr(settings))

    def test_percent_password_not_interpolated(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config.ini'
            path.write_text('[mysql]\npassword = p%40ss\n', encoding='utf-8')
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(load_settings(path).mysql.password.get_secret_value(), 'p%40ss')

    def test_invalid_ranges_fail_fast(self):
        for data in ({'mysql': {'port': 0}}, {'retrieval': {'candidate_m': 11}},
                     {'retrieval': {'chunk_overlap': 300}}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                Settings(**data)


class MySQLTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = MySQLClient(Settings().mysql)
        self.pool = MagicMock()
        self.connection = self.pool.get_connection.return_value
        self.cursor = self.connection.cursor.return_value
        self.client._pool = self.pool

    async def test_query_parameters_and_return_to_pool(self):
        self.cursor.fetchall.return_value = [{'ok': 1}]
        result = await self.client.fetch_one('SELECT %s AS ok', (1,))
        self.assertEqual(result, {'ok': 1})
        self.cursor.execute.assert_called_once_with('SELECT %s AS ok', (1,))
        self.connection.commit.assert_called_once()
        self.cursor.close.assert_called_once()
        self.connection.close.assert_called_once()

    async def test_transaction_rolls_back_on_second_statement(self):
        self.cursor.execute.side_effect = [None, RuntimeError('write failed')]
        with self.assertRaisesRegex(RuntimeError, 'write failed'):
            await self.client.transaction([('INSERT INTO t VALUES (%s)', (1,)),
                                           ('INSERT INTO t VALUES (%s)', (2,))])
        self.connection.rollback.assert_called_once()
        self.connection.commit.assert_not_called()
        self.cursor.close.assert_called_once()
        self.connection.close.assert_called_once()

    async def test_pool_is_lazy_and_uses_config(self):
        client = MySQLClient(Settings().mysql)
        with patch('app.db.mysql.MySQLConnectionPool', return_value=self.pool) as factory:
            factory.assert_not_called()
            self.cursor.fetchall.return_value = [{'ok': 1}]
            self.assertTrue(await client.ping())
            self.assertEqual(factory.call_args.kwargs['database'], 'subjects_kg')
            await client.ping()
            factory.assert_called_once()


class RedisTests(unittest.IsolatedAsyncioTestCase):
    async def test_json_ttl_delete_and_close(self):
        with patch('app.db.redis.Redis') as factory:
            sdk = AsyncMock()
            factory.return_value = sdk
            client = RedisClient(Settings().redis)
            await client.set_json('qa:ctx:1', {'text': '你好'}, ttl=60)
            sdk.set.assert_awaited_once_with('qa:ctx:1', '{"text": "你好"}', ex=60)
            sdk.get.return_value = '{"text": "你好"}'
            self.assertEqual(await client.get_json('qa:ctx:1'), {'text': '你好'})
            sdk.get.return_value = None
            self.assertIsNone(await client.get_json('missing'))
            self.assertEqual(await client.delete(), 0)
            sdk.delete.assert_not_awaited()
            with self.assertRaises(ValueError):
                await client.set_json('key', {}, ttl=0)
            await client.close()
            sdk.aclose.assert_awaited_once()


class ModelTests(unittest.IsolatedAsyncioTestCase):
    def build_client(self, handler):
        config = Settings(llm={'api_key': 'offline-test', 'model': 'qwen-plus'})
        client = LLMClient(config.llm)
        client._client = AsyncOpenAI(api_key='offline-test', base_url='https://test.invalid/v1',
                                     max_retries=0,
                                     http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        self.addAsyncCleanup(client.close)
        return client

    async def test_chat_uses_qwen_and_parses_real_sdk_response(self):
        def handler(request):
            self.assertEqual(request.url.path, '/v1/chat/completions')
            body = json.loads(request.content)
            self.assertEqual(body['model'], 'qwen-plus')
            self.assertEqual(body['messages'][0]['content'], '你好')
            return httpx.Response(200, json={'id': 'test', 'object': 'chat.completion',
                'created': 0, 'model': 'qwen-plus', 'choices': [
                    {'index': 0, 'message': {'role': 'assistant', 'content': '你好，同学'},
                     'finish_reason': 'stop'}]})
        client = self.build_client(handler)
        self.assertEqual(await client.chat([{'role': 'user', 'content': '你好'}]), '你好，同学')

    async def test_stream_skips_empty_choices_and_closes_response(self):
        chunks = [{'choices': []}, {'choices': [{'index': 0, 'delta': {'content': '你'}}]},
                  {'choices': [{'index': 0, 'delta': {'content': '好'}}]}]
        def handler(request):
            self.assertTrue(json.loads(request.content)['stream'])
            content = ''.join('data: ' + json.dumps(chunk) + '\n\n' for chunk in chunks)
            return httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                                  text=content + 'data: [DONE]\n\n')
        client = self.build_client(handler)
        self.assertEqual(''.join([part async for part in client.stream(
            [{'role': 'user', 'content': '你好'}])]), '你好')

    async def test_missing_key_fails_without_network(self):
        client = LLMClient(Settings().llm)
        with self.assertRaisesRegex(ValueError, 'DASHSCOPE_API_KEY'):
            await client.chat([{'role': 'user', 'content': '你好'}])

class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_context_closes_all_clients_after_business_error(self):
        with patch('app.clients.RedisClient') as redis, patch('app.clients.LLMClient') as llm:
            for factory in (redis, llm):
                factory.return_value.close = AsyncMock()
            redis.return_value.close.side_effect = RuntimeError('cleanup failed')
            with self.assertRaisesRegex(ValueError, 'business failed'):
                async with create_clients(Settings()):
                    raise ValueError('business failed')
            for factory in (redis, llm):
                factory.return_value.close.assert_awaited_once()
