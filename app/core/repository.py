"""MySQL 会话、消息及学科存储。"""
import base64
import json
from datetime import datetime, timezone
from uuid import uuid4

from app.config import PROJECT_ROOT
from app.core.errors import ServiceError, missing_session


def timestamp(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if isinstance(value, datetime) else value


def session_data(row):
    return {key: timestamp(row[key]) for key in ('id', 'title', 'created_at', 'updated_at')}


class Repository:
    def __init__(self, db):
        self.db = db

    async def initialize(self):
        sql = (PROJECT_ROOT / 'deploy/init.sql').read_text(encoding='utf-8')
        for statement in sql.split(';'):
            if statement.strip():
                await self.db.execute(statement)
        columns = await self.db.fetch_all('SHOW COLUMNS FROM chat_session')
        if not any(row['Field'] == 'context_version' for row in columns):
            await self.db.execute('ALTER TABLE chat_session ADD COLUMN context_version BIGINT NOT NULL DEFAULT 0')

    async def owned(self, session_id, client_id):
        row = await self.db.fetch_one('SELECT * FROM chat_session WHERE id=%s AND client_id=%s',
                                     (session_id, client_id))
        if row is None:
            raise missing_session()
        return row

    async def create(self, client_id, title='新会话', session_id=None):
        session_id = session_id or str(uuid4())
        await self.db.execute('INSERT IGNORE INTO chat_session(id,client_id,title) VALUES (%s,%s,%s)',
                              (session_id, client_id, title or '新会话'))
        return await self.owned(session_id, client_id)

    async def ensure(self, session_id, client_id):
        # 不允许 INSERT IGNORE 后把别人的会话当成新建成功。
        return await self.create(client_id, session_id=session_id)

    async def sessions(self, client_id, limit, cursor):
        params = [client_id]
        clause = ''
        if cursor:
            try:
                if cursor.startswith('v1_'):
                    time, session_id = json.loads(base64.urlsafe_b64decode(cursor[3:] + '=' * (-len(cursor[3:]) % 4)))
                    moment = datetime.fromisoformat(time).replace(tzinfo=None)
                    clause = ' AND (updated_at<%s OR (updated_at=%s AND id<%s))'
                    params.extend((moment, moment, session_id))
                else:
                    moment = datetime.fromisoformat(cursor).replace(tzinfo=None)
                    clause = ' AND updated_at<%s'
                    params.append(moment)
            except (ValueError, TypeError, json.JSONDecodeError, UnicodeError):
                raise ServiceError(400, 40001, '会话分页游标无效')
        rows = await self.db.fetch_all('SELECT * FROM chat_session WHERE client_id=%s' + clause +
            ' ORDER BY updated_at DESC,id DESC LIMIT %s', tuple(params + [limit + 1]))
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            tail = items[-1]
            value = json.dumps([timestamp(tail['updated_at']), tail['id']]).encode()
            next_cursor = 'v1_' + base64.urlsafe_b64encode(value).decode().rstrip('=')
        return {'items': [session_data(row) for row in items], 'has_more': len(rows) > limit,
                'next_cursor': next_cursor}

    async def messages(self, session_id, client_id, limit, before_id=None):
        await self.owned(session_id, client_id)
        clause = ' AND id<%s' if before_id else ''
        params = (session_id, before_id, limit + 1) if before_id else (session_id, limit + 1)
        rows = await self.db.fetch_all('SELECT * FROM chat_message WHERE session_id=%s' + clause +
                                       ' ORDER BY id DESC LIMIT %s', params)
        items = []
        for row in rows[:limit]:
            item = {key: timestamp(row[key]) for key in ('id', 'role', 'content', 'intent', 'status', 'created_at')}
            item['references'] = self.decode(row.get('references_json'), [])
            item['subjects'] = self.decode(row.get('subjects'), [])
            item['usage'] = self.decode(row.get('token_usage'), {})
            item['latency_ms'] = row.get('latency_ms')
            items.append(item)
        return {'items': items, 'has_more': len(rows) > limit,
                'next_before_id': items[-1]['id'] if len(rows) > limit else None}

    @staticmethod
    def decode(value, default):
        return json.loads(value) if isinstance(value, (str, bytes)) else value if value is not None else default

    async def history(self, session_id, count):
        rows = await self.db.fetch_all("SELECT role,content FROM chat_message WHERE session_id=%s "
            "AND intent='qa' AND status IN ('ok','interrupted') AND content<>'' ORDER BY id DESC LIMIT %s",
            (session_id, count))
        return list(reversed(rows))

    async def clear(self, session_id, client_id):
        await self.owned(session_id, client_id)
        # 同一连接、同一事务统计删除数并更新版本。
        def operation():
            with self.db._cursor() as (_, cursor):
                cursor.execute('DELETE FROM chat_message WHERE session_id=%s', (session_id,))
                deleted = cursor.rowcount
                cursor.execute('UPDATE chat_session SET context_version=context_version+1, '
                               'updated_at=UTC_TIMESTAMP(3) WHERE id=%s', (session_id,))
                return deleted
        import asyncio
        return await asyncio.to_thread(operation)

    async def delete(self, session_id, client_id):
        await self.owned(session_id, client_id)
        await self.db.execute('DELETE FROM chat_session WHERE id=%s AND client_id=%s', (session_id, client_id))

    async def subjects(self):
        return await self.db.fetch_all('SELECT code,name,enabled FROM subject ORDER BY sort_order,code')

    async def start_turn(self, session_id, question, intent, subjects):
        return await self.db.start_turn(session_id, question, intent, subjects)

    async def finish_turn(self, session_id, message_id, answer, refs, status, latency_ms, usage):
        await self.db.transaction([
            ('UPDATE chat_message SET content=%s,references_json=%s,status=%s,latency_ms=%s,token_usage=%s '
             'WHERE id=%s AND session_id=%s',
             (answer, json.dumps(refs, ensure_ascii=False), status, latency_ms, json.dumps(usage), message_id, session_id)),
            ('UPDATE chat_session SET context_version=context_version+1,updated_at=UTC_TIMESTAMP(3) WHERE id=%s',
             (session_id,))])
