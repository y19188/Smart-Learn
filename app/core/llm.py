"""DashScope OpenAI 兼容接口，可调用配置中的千问或 DeepSeek 模型。"""
from collections.abc import AsyncIterator

from openai import AsyncOpenAI

from app.config import LLMSettings


class LLMClient:
    def __init__(self, settings: LLMSettings):
        self.settings = settings
        self._client = None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            key = self.settings.api_key.get_secret_value()
            if not key:
                raise ValueError('请设置环境变量 DASHSCOPE_API_KEY')
            self._client = AsyncOpenAI(
                api_key=key, base_url=self.settings.dashscope_base_url,
                timeout=self.settings.timeout_seconds, max_retries=self.settings.max_retries,
            )
        return self._client

    def _options(self, messages, model):
        if not messages:
            raise ValueError('messages 不能为空')
        return dict(model=model or self.settings.model, messages=messages,
                    temperature=self.settings.temperature, max_tokens=self.settings.max_tokens)

    async def chat(self, messages: list[dict], *, model: str | None = None) -> str:
        response = await self.client.chat.completions.create(**self._options(messages, model))
        return response.choices[0].message.content or ''

    async def complete(self, messages: list[dict]) -> dict:
        response = await self.client.chat.completions.create(**self._options(messages, None))
        return {'answer': response.choices[0].message.content or '',
                'usage': response.usage.model_dump() if response.usage else {}}

    async def rewrite(self, messages: list[dict]) -> str:
        options = self._options(messages, None)
        options.update(temperature=0, max_tokens=80)
        response = await self.client.with_options(timeout=1, max_retries=0).chat.completions.create(**options)
        return response.choices[0].message.content or ''

    async def stream_events(self, messages: list[dict]) -> AsyncIterator[dict]:
        response = await self.client.chat.completions.create(
            **self._options(messages, None), stream=True, stream_options={'include_usage': True})
        try:
            async for chunk in response:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield {'content': chunk.choices[0].delta.content}
                if chunk.usage:
                    yield {'usage': chunk.usage.model_dump()}
        finally:
            await response.close()

    async def stream(self, messages: list[dict], *, model: str | None = None) -> AsyncIterator[str]:
        response = await self.client.chat.completions.create(
            **self._options(messages, model), stream=True)
        try:
            async for chunk in response:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        finally:
            await response.close()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
