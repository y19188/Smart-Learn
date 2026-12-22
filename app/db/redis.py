"""异步 Redis 与 JSON 缓存封装；连接失败由调用方决定降级方式。"""
import json

from redis.asyncio import Redis

from app.config import RedisSettings


class RedisClient:
    def __init__(self, settings: RedisSettings):
        self.client = Redis(
            host=settings.host, port=settings.port, db=settings.db,
            password=settings.password.get_secret_value() or None,
            decode_responses=True,
            socket_connect_timeout=settings.timeout_seconds,
            socket_timeout=settings.timeout_seconds,
        )

    async def ping(self) -> bool:
        return await self.client.ping()

    async def get_json(self, key: str):
        value = await self.client.get(key)
        return json.loads(value) if value is not None else None

    async def set_json(self, key: str, value, ttl: int = 1800) -> None:
        if ttl <= 0:
            raise ValueError('ttl 必须大于 0')
        await self.client.set(key, json.dumps(value, ensure_ascii=False), ex=ttl)

    async def delete(self, *keys: str) -> int:
        return await self.client.delete(*keys) if keys else 0

    async def close(self) -> None:
        await self.client.aclose()
