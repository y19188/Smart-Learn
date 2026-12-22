"""真实服务集成测试，使用独立客户端并清理本次创建的会话。

python -m tests.backend_integration --base-url http://127.0.0.1:8001
加 --live-model 验证在线 RAG、SSE 及停止生成，会调用配置的付费模型。
"""
import argparse
import json
from uuid import uuid4

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8001')
    parser.add_argument('--live-model', action='store_true')
    args = parser.parse_args()
    owner = str(uuid4())
    session_ids = []
    with httpx.Client(base_url=args.base_url, headers={'X-Client-Id': owner}, timeout=150) as client:
        def data(response, expected=200):
            assert response.status_code == expected, (response.status_code, response.text[:500])
            result = response.json()
            assert result['code'] == 0
            assert result['request_id'] == response.headers['X-Request-Id']
            return result['data']

        try:
            ready = client.get('/api/health/ready')
            assert ready.status_code == 200, ready.text
            assert ready.json()['components']['keyword_index']['chunks'] == 99
            print('Readiness MySQL/Redis/keyword index/key: PASS', flush=True)
            subjects = data(client.get('/api/subjects'))
            assert any(row['code'] == 'ai' and row['enabled'] for row in subjects)
            for _ in range(3):
                created = data(client.post('/api/sessions'), 201)
                session_ids.append(created['session_id'])
            sid = session_ids[0]
            reply = data(client.post('/api/chat', json={
                'session_id': sid, 'question': '你好！', 'subjects': ['ai']}))
            assert reply['intent'] == 'greeting' and reply['answer']
            history = data(client.get(f'/api/sessions/{sid}/messages', params={'limit': 1}))
            assert history['has_more'] and history['items'][0]['role'] == 'assistant'
            older = data(client.get(f'/api/sessions/{sid}/messages', params={
                'limit': 1, 'before_id': history['next_before_id']}))
            assert older['items'][0]['role'] == 'user'
            first_page = data(client.get('/api/sessions', params={'limit': 1}))
            assert first_page['has_more']
            second_page = data(client.get('/api/sessions', params={'limit': 1, 'cursor': first_page['next_cursor']}))
            assert first_page['items'][0]['id'] != second_page['items'][0]['id']
            denied = client.get(f'/api/sessions/{sid}/messages', headers={'X-Client-Id': str(uuid4())})
            assert denied.status_code == 404 and denied.json()['code'] == 40401
            denied = client.post('/api/chat', headers={'X-Client-Id': str(uuid4())},
                json={'session_id': sid, 'question': '你好', 'subjects': ['ai']})
            assert denied.status_code == 404
            cleared = data(client.delete(f'/api/sessions/{sid}/messages'))
            assert cleared['deleted'] == 2
            assert data(client.get(f'/api/sessions/{sid}/messages'))['items'] == []
            greeting_stream = client.post('/api/chat/stream', json={
                'session_id': sid, 'question': '谢谢', 'subjects': ['ai']})
            assert greeting_stream.status_code == 200
            assert 'event: meta' in greeting_stream.text and 'event: done' in greeting_stream.text
            print('Session CRUD/pagination/ownership/cache/SSE template: PASS', flush=True)
            if args.live_model:
                reply = data(client.post('/api/chat', json={
                    'session_id': sid, 'question': '什么是大语言模型？请简要解释。', 'subjects': ['ai']}))
                assert reply['answer'] and reply['references'] and reply['usage']
                print('Online RAG answer/references/usage: PASS', flush=True)
                with client.stream('POST', '/api/chat/stream', json={'session_id': session_ids[1],
                    'question': '请简要介绍大语言模型的特点。', 'subjects': ['ai']}) as response:
                    assert response.status_code == 200
                    events, event = [], None
                    answer = ''
                    for line in response.iter_lines():
                        if line.startswith('event: '):
                            event = line[7:]
                        elif line.startswith('data: '):
                            item = json.loads(line[6:])
                            events.append(event)
                            if event == 'error':
                                raise AssertionError(item)
                            if event == 'delta':
                                answer += item['content']
                            if event == 'done':
                                assert item['status'] == 'ok' and item['usage']
                    assert events[0] == 'meta' and events[-1] == 'done' and answer
                persisted = data(client.get(f'/api/sessions/{session_ids[1]}/messages'))
                assert persisted['items'][0]['content'] == answer
                print('Online SSE meta/delta/done/usage/persistence: PASS', flush=True)
                with client.stream('POST', '/api/chat/stream', json={'session_id': session_ids[2],
                    'question': '什么是大语言模型？请详细解释。',
                    'subjects': ['ai']}) as response:
                    assert response.status_code == 200
                    request_id, event, partial, stopped = None, None, '', False
                    for line in response.iter_lines():
                        if line.startswith('event: '):
                            event = line[7:]
                        elif line.startswith('data: '):
                            item = json.loads(line[6:])
                            if event == 'meta':
                                request_id = item['request_id']
                            elif event == 'delta':
                                partial += item['content']
                                if not stopped:
                                    rejected = client.post(f'/api/chat/stream/{request_id}/stop',
                                        headers={'X-Client-Id': str(uuid4())})
                                    assert rejected.status_code == 404
                                    data(client.post(f'/api/chat/stream/{request_id}/stop'))
                                    stopped = True
                            elif event == 'error':
                                raise AssertionError(item)
                            elif event == 'done':
                                assert stopped, '生成结束前未收到正文，未能发起停止请求'
                                assert item['status'] == 'interrupted'
                    assert stopped and partial
                persisted = data(client.get(f'/api/sessions/{session_ids[2]}/messages'))
                assert persisted['items'][0]['status'] == 'interrupted'
                assert persisted['items'][0]['content'] == partial
                print('Online stop ownership/partial answer/interrupted persistence: PASS', flush=True)
        finally:
            for sid in session_ids:
                response = client.delete(f'/api/sessions/{sid}')
                assert response.status_code in (200, 404), response.text


if __name__ == '__main__':
    main()
