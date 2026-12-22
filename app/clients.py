"""统一管理 MySQL、Redis 和 DeepSeek 客户端。"""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass

from app.config import Settings, load_settings
from app.core.llm import LLMClient
from app.db.mysql import MySQLClient
from app.db.redis import RedisClient


@dataclass
class Clients:
    mysql: MySQLClient
    redis: RedisClient
    llm: LLMClient


@asynccontextmanager
async def create_clients(settings: Settings | None = None):
    settings = settings or load_settings()
    llm = LLMClient(settings.llm)
    clients = Clients(mysql=MySQLClient(settings.mysql), redis=RedisClient(settings.redis), llm=llm)
    try:
        yield clients
    finally:
        closers = [clients.redis.close(), clients.llm.close()]
        results = await asyncio.gather(*closers, return_exceptions=True)
        # 尽量关闭全部资源，同时保留业务异常。
        import sys
        if sys.exc_info()[0] is None:
            for result in results:
                if isinstance(result, BaseException):
                    raise result
