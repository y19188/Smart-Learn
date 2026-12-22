"""本地关键词检索与不调用嵌入/重排接口的回归测试。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from docx import Document
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.clients import create_clients
from app.config import Settings
from app.core.keyword import KeywordIndex, KeywordIndexError, tokenize
from app.core.llm import LLMClient
from app.core.rag import RAGService
from app.core.retrieval import RetrievalService
from app.main import create_app


def document(path, title, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    file = Document()
    file.add_heading(title, level=1)
    file.add_paragraph(text)
    file.save(path)


class KeywordTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.data = self.root / 'data'
        document(self.data / 'ai_data/llm.docx', '大语言模型',
                 '大语言模型是一种人工智能模型，能够理解和生成人类语言，处理问答与翻译任务。')
        document(self.data / 'java_data/java.docx', 'Java 课程',
                 'Java 虚拟机 JVM 提供垃圾回收功能。Spring 是 Java 应用开发框架。')
        self.settings = Settings(retrieval={'data_dir': str(self.data),
            'keyword_index_path': str(self.root / 'index.sqlite3')},
            llm={'model': 'deepseek-v4.1-flash-1017'})
        self.index = KeywordIndex(self.settings)
        with patch('httpx.AsyncClient.send', side_effect=AssertionError('indexing must be local')):
            await self.index.refresh()
        self.service = RetrievalService(self.settings, self.index)

    async def test_chinese_keyword_and_file_reference(self):
        hits = await self.service.query('什么是大语言模型？', ['ai'])
        self.assertEqual(hits[0]['source'], 'ai_data/llm.docx')
        self.assertIn('理解和生成', hits[0]['text'])
        self.assertGreater(hits[0]['score'], 0)
        self.assertEqual(hits[0]['page_start'], 0)

    async def test_english_alias_and_subject_filter(self):
        self.assertTrue(await self.service.query('LLM 是什么？', ['ai']))
        self.assertEqual(await self.service.query('LLM 是什么？', ['java']), [])
        hits = await self.service.query('JVM 垃圾回收', ['java'])
        self.assertEqual(hits[0]['source'], 'java_data/java.docx')

    async def test_no_match_and_punctuation_are_safe(self):
        for query in ('zxqwvunmatched999', '" OR * ()', "'; DROP TABLE chunks; --"):
            self.assertEqual(await self.service.query(query), [])
        self.assertEqual((await self.index.stats())['files'], 2)

    async def test_incremental_refresh_skips_unchanged_documents(self):
        before = await self.index.stats()
        with patch('app.core.keyword.parse_document', side_effect=AssertionError('unchanged files must not be parsed')):
            report = await self.index.refresh()
        self.assertTrue(all(item['status'] == 'skipped' for item in report))
        self.assertEqual(await self.index.stats(), before)

    async def test_changed_document_replaces_old_fulltext_entries(self):
        file = self.data / 'ai_data/topic.docx'
        document(file, '更新测试', 'oldtopicword 用于验证旧索引删除。')
        await self.index.refresh()
        self.assertTrue(await self.service.query('oldtopicword', ['ai']))
        document(file, '更新测试', 'newtopicword 用于验证新索引生效。')
        await self.index.refresh()
        self.assertEqual(await self.service.query('oldtopicword', ['ai']), [])
        self.assertTrue(await self.service.query('newtopicword', ['ai']))
        self.assertEqual((await self.index.stats())['files'], 3)

    async def test_deleted_document_is_removed(self):
        (self.data / 'java_data/java.docx').unlink()
        report = await self.index.refresh()
        self.assertTrue(any(item['status'] == 'removed' for item in report))
        self.assertEqual(await self.service.query('JVM', ['java']), [])
        self.assertEqual((await self.index.stats())['files'], 1)

    async def test_subject_only_refresh_preserves_other_subjects(self):
        await self.index.refresh(self.data / 'ai_data')
        self.assertEqual((await self.index.stats())['files'], 2)
        self.assertTrue(await self.service.query('JVM', ['java']))

    async def test_parse_failure_preserves_existing_index(self):
        before = await self.index.stats()
        (self.data / 'ai_data/broken.docx').write_bytes(b'not a docx')
        with self.assertRaises(Exception):
            await self.index.refresh()
        self.assertEqual(await self.index.stats(), before)
        self.assertTrue(await self.service.query('大语言模型'))

    async def test_force_rebuild_does_not_duplicate_rows(self):
        before = await self.index.stats()
        await self.index.refresh(force=True)
        self.assertEqual(await self.index.stats(), before)

    async def test_empty_directory_does_not_erase_index(self):
        empty = self.root / 'empty'
        empty.mkdir()
        before = await self.index.stats()
        with self.assertRaises(ValueError):
            await self.index.refresh(empty)
        self.assertEqual(await self.index.stats(), before)

    async def test_dry_run_does_not_create_index(self):
        target = self.root / 'preview.sqlite3'
        preview = KeywordIndex(self.settings, path=target)
        report = await preview.refresh(dry_run=True)
        self.assertTrue(all(item['status'] == 'dry-run' for item in report))
        self.assertFalse(target.exists())

    async def test_query_endpoint_works_without_api_key_and_without_network(self):
        with patch('httpx.AsyncClient.send', side_effect=AssertionError('search must be local')):
            with TestClient(create_app(self.settings, retrieval=self.service)) as client:
                response = client.post('/api/query', json={'question': '什么是大语言模型？', 'subjects': ['ai']})
                self.assertEqual(response.status_code, 200)
                self.assertGreater(response.json()['count'], 0)

    async def test_rag_only_calls_deepseek_chat_endpoint(self):
        self.settings.llm.api_key = 'offline-test'
        paths = []

        def handler(request):
            paths.append(request.url.path)
            self.assertEqual(request.url.path, '/v1/chat/completions')
            body = json.loads(request.content)
            self.assertEqual(body['model'], 'deepseek-v4.1-flash-1017')
            self.assertIn('理解和生成', body['messages'][0]['content'])
            return httpx.Response(200, json={'id': 'offline', 'object': 'chat.completion', 'created': 0,
                'model': body['model'], 'choices': [{'index': 0, 'finish_reason': 'stop',
                    'message': {'role': 'assistant', 'content': '大语言模型用于理解和生成人类语言。[1]'}}],
                'usage': {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30}})

        llm = LLMClient(self.settings.llm)
        llm._client = AsyncOpenAI(api_key='offline-test', base_url='https://test.invalid/v1',
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            rag = RAGService(self.settings, self.service, llm)
            prepared = await rag.prepare('什么是大语言模型？', [], ['ai'], ['人工智能'])
            self.assertTrue(prepared['references'])
            result = await llm.complete(prepared['messages'])
            self.assertIn('[1]', result['answer'])
            self.assertEqual(paths, ['/v1/chat/completions'])
        finally:
            await llm.close()

    async def test_missing_index_has_clear_error(self):
        missing = KeywordIndex(self.settings, path=self.root / 'missing.sqlite3')
        with self.assertRaises(KeywordIndexError):
            await missing.search('人工智能')

    async def test_tokenizer_does_not_depend_on_online_models(self):
        terms = tokenize('什么是 LLM 与人工智能？', query=True)
        self.assertIn('llm', terms)
        self.assertIn('语言', terms)
        self.assertIn('人工', terms)


class ClientFactoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_factory_only_creates_required_clients(self):
        async with create_clients(Settings()) as clients:
            self.assertEqual(set(vars(clients)), {'mysql', 'redis', 'llm'})
