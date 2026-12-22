import unittest
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app


class FrontendFilesTests(unittest.TestCase):
    def test_home_and_local_assets_are_served_with_security_headers(self):
        with TestClient(create_app(Settings(), initialize=False)) as client:
            response = client.get('/')
            self.assertEqual(response.status_code, 200)
            self.assertIn('Smart-Learn', response.text)
            self.assertIn('chat-form', response.text)
            self.assertIn('Smart-Learn', client.get('/openapi.json').json()['info']['title'])
            self.assertIn("script-src 'self'", response.headers['content-security-policy'])
            for path in ('css/app.css', 'js/app.js', 'js/sse.js', 'vendor/marked.js',
                         'vendor/purify.min.js', 'vendor/highlight.min.js', 'favicon.svg', 'study.svg'):
                response = client.get('/static/' + path)
                self.assertEqual(response.status_code, 200, path)
                self.assertEqual(response.headers['x-content-type-options'], 'nosniff')

    def test_private_configuration_and_source_are_not_static_files(self):
        with TestClient(create_app(Settings(), initialize=False)) as client:
            for path in ('/documents/config.ini', '/static/%2e%2e/%2e%2e/documents/config.ini',
                         '/static/%2e%2e/main.py'):
                response = client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn('[llm]', response.text)
