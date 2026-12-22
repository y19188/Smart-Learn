import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.offline.chunker import build_rows, split_text
from app.offline.parser import Section, clean_text


class ChunkTests(unittest.TestCase):
    def test_overlap_bounds_and_complete_coverage(self):
        text = ''.join(chr(0x4e00 + i) for i in range(2200))
        chunks = split_text(text, 300, 50)
        self.assertTrue(all(len(part) <= 300 for part in chunks))
        self.assertEqual(chunks[0] + ''.join(part[50:] for part in chunks[1:]), text)

    def test_sentence_boundary(self):
        chunks = split_text('甲' * 179 + '。' + '乙' * 150, 300, 50)
        self.assertTrue(chunks[0].endswith('。'))
        self.assertEqual(chunks[0][-50:], chunks[1][:50])

    def test_parent_mapping_and_page_reference(self):
        rows = build_rows([Section('学习人工智能。' * 300, '入门', 2)],
                          'ai_data/a.pdf', 'ai', 'a' * 64, Settings())
        self.assertTrue(all(len(row['child_text']) <= 300 for row in rows))
        self.assertTrue(all(len(row['parent_text']) <= 1200 for row in rows))
        self.assertTrue(all(row['page_start'] == 2 for row in rows))
        for row in rows:
            self.assertIn(row['child_text'], row['parent_text'])

    def test_text_cleaning(self):
        self.assertEqual(clean_text('Ａ\x00   B\r\n\n\nC'), 'A B\n\nC')


class QueryAPITests(unittest.TestCase):
    def setUp(self):
        self.service = AsyncMock()
        self.service.query.return_value = []
        self.context = TestClient(create_app(Settings(), self.service))
        self.client = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)

    def test_query_contract(self):
        response = self.client.post('/api/query', json={'question': '什么是AI？', 'subjects': ['ai']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'question': '什么是AI？', 'count': 0, 'results': []})
        self.service.query.assert_awaited_once_with('什么是AI？', ['ai'], 10, 3)

    def test_invalid_input_never_searches(self):
        for payload, expected in [({'question': ' '}, 422), ({'question': 'a' * 2001}, 422),
            ({'question': 'AI', 'subjects': ['unknown']}, 400),
            ({'question': 'AI', 'top_k': 2, 'parent_limit': 3}, 400)]:
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post('/api/query', json=payload).status_code, expected)
        self.service.query.assert_not_awaited()

    def test_missing_index_returns_clear_service_error(self):
        with TestClient(create_app(Settings(), initialize=False)) as client:
            response = client.post('/api/query', json={'question': 'AI'})
            self.assertEqual(response.status_code, 503)
            self.assertIn('关键词索引', response.json()['detail'])
