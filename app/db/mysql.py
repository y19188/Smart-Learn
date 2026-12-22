"""同步驱动在线程中执行，写入成功提交，失败回滚。"""
import asyncio
import threading
from contextlib import contextmanager
from uuid import uuid4

from mysql.connector.pooling import MySQLConnectionPool

from app.config import MySQLSettings


class MySQLClient:
    def __init__(self, settings: MySQLSettings):
        self.settings = settings
        self._pool = None
        self._lock = threading.Lock()

    def _get_pool(self):
        with self._lock:
            if self._pool is None:
                self._pool = MySQLConnectionPool(
                    pool_name=f'edurag_{uuid4().hex[:12]}',
                    pool_size=self.settings.pool_size,
                    host=self.settings.host, port=self.settings.port,
                    user=self.settings.user,
                    password=self.settings.password.get_secret_value(),
                    database=self.settings.database,
                    connection_timeout=self.settings.connection_timeout,
                    charset='utf8mb4', autocommit=False,
                    time_zone='+00:00',
                )
            return self._pool

    @contextmanager
    def _cursor(self):
        connection = self._get_pool().get_connection()
        cursor = None
        try:
            cursor = connection.cursor(dictionary=True)
            yield connection, cursor
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                connection.close()  # 归还连接池

    def _fetch_all(self, sql, params):
        with self._cursor() as (_, cursor):
            cursor.execute(sql, params)
            return cursor.fetchall()

    async def fetch_all(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        return await asyncio.to_thread(self._fetch_all, sql, params)

    async def fetch_one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    def _execute(self, sql, params):
        with self._cursor() as (_, cursor):
            cursor.execute(sql, params)
            return {'rowcount': cursor.rowcount, 'lastrowid': cursor.lastrowid}

    async def execute(self, sql: str, params: tuple | dict = ()) -> dict:
        """调用方使用 %s 或 %(name)s 占位符，不拼接用户输入。"""
        return await asyncio.to_thread(self._execute, sql, params)

    def _transaction(self, statements):
        with self._cursor() as (_, cursor):
            for sql, params in statements:
                cursor.execute(sql, params)

    async def transaction(self, statements: list[tuple[str, tuple | dict]]) -> None:
        await asyncio.to_thread(self._transaction, statements)

    async def ping(self) -> bool:
        return (await self.fetch_one('SELECT 1 AS ok')) == {'ok': 1}

    def _start_turn(self, session_id, question, intent, subjects):
        import json
        with self._cursor() as (_, cursor):
            cursor.execute('INSERT INTO chat_message (session_id,role,content,intent,subjects,status) '
                           'VALUES (%s,%s,%s,%s,%s,%s)',
                           (session_id, 'user', question, intent, json.dumps(subjects), 'ok'))
            cursor.execute('INSERT INTO chat_message (session_id,role,content,intent,subjects,status) '
                           'VALUES (%s,%s,%s,%s,%s,%s)',
                           (session_id, 'assistant', '', intent, json.dumps(subjects), 'pending'))
            message_id = cursor.lastrowid
            cursor.execute("UPDATE chat_session SET title=IF(title='新会话',%s,title), "
                           'updated_at=UTC_TIMESTAMP(3), context_version=context_version+1 WHERE id=%s',
                           (question[:30], session_id))
            return message_id

    async def start_turn(self, session_id, question, intent, subjects):
        return await asyncio.to_thread(self._start_turn, session_id, question, intent, subjects)
