"""显式运行一次真实问答，核验 MySQL 与 Redis 写入并清理测试会话。

python -m tests.storage_integration
--warm-context 可将现有会话的最近技术问答回填 Redis，不修改 MySQL 记录。
会调用一次当前配置的 DeepSeek。
"""
import argparse
import asyncio
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx

from app.config import load_settings
from app.core.backend import Backend
from app.core.repository import Repository
from app.db.mysql import MySQLClient
from app.db.redis import RedisClient


async def main(warm=False):
    settings = load_settings()
    db = MySQLClient(settings.mysql.model_copy(update={'pool_size': 1}))
    cache = RedisClient(settings.redis)
    owner, sid = str(uuid4()), None
    try:
        async with httpx.AsyncClient(base_url='http://127.0.0.1:8001',
            headers={'X-Client-Id': owner}, timeout=150) as client:
            for _ in range(30):
                try:
                    if (await client.get('/api/health/ready')).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1)
            else:
                raise RuntimeError('后端服务未就绪')
            response = await client.post('/api/sessions')
            response.raise_for_status()
            sid = response.json()['data']['session_id']
            try:
                response = await client.post('/api/chat', json={'session_id': sid,
                    'question': '用一句话解释 Python 字典是什么。', 'subjects': ['ai']})
                response.raise_for_status()
                answer = response.json()['data']['answer']
                messages = await db.fetch_all('SELECT role,content,status FROM chat_message '
                    'WHERE session_id=%s ORDER BY id', (sid,))
                assert len(messages) == 2
                assert messages[0]['role'] == 'user' and messages[1]['content'] == answer
                assert messages[1]['status'] == 'ok'
                key = f'qa:ctx:{sid}'
                cached = await cache.get_json(key)
                assert cached and len(cached['items']) == 2
                assert cached['items'][-1]['content'] == answer
                version = await db.fetch_one('SELECT context_version FROM chat_session WHERE id=%s', (sid,))
                assert cached['version'] == version['context_version']
                ttl = await cache.client.ttl(key)
                assert 1700 < ttl <= 1800
                print(f'MySQL persisted 2 messages; Redis cached 2 messages; TTL={ttl}s: PASS', flush=True)
                response = await client.delete(f'/api/sessions/{sid}/messages')
                response.raise_for_status()
                assert response.json()['data']['deleted'] == 2
                assert await cache.get_json(key) is None
                print('Clear history deletes MySQL messages and Redis context: PASS', flush=True)
            finally:
                response = await client.delete(f'/api/sessions/{sid}')
                response.raise_for_status()
        if warm:
            backend = Backend(settings, SimpleNamespace(redis=cache), Repository(db), None)
            sessions = await db.fetch_all('SELECT id,client_id FROM chat_session ORDER BY updated_at DESC LIMIT 100')
            for session in sessions:
                await backend.refresh_context(session['id'], session['client_id'])
            keys = [key async for key in cache.client.scan_iter(match='qa:ctx:*', count=100)]
            print('Existing session context keys restored:', len(keys), flush=True)
        for table in ('chat_session', 'chat_message'):
            print('Current MySQL', table, await db.fetch_one('SELECT COUNT(*) AS count FROM ' + table))
    finally:
        await cache.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--warm-context', action='store_true')
    asyncio.run(main(parser.parse_args().warm_context))
