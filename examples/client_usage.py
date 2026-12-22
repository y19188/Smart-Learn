"""从 01-vibe-coding 目录执行：python -m examples.client_usage。

PowerShell 设置模型调用所需环境变量：
  $env:DASHSCOPE_API_KEY = '你的 API Key'
  $env:LLM_MODEL = 'qwen-plus'

默认仅检查本地配置，不连接服务。
--check-services：只读检查 MySQL、Redis。
--chat：调用付费模型接口，演示普通及流式对话。
"""
import argparse
import asyncio

from app.clients import create_clients
from app.config import load_settings


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-services', action='store_true')
    parser.add_argument('--chat', action='store_true')
    args = parser.parse_args()
    settings = load_settings()
    print(f'配置加载成功，当前模型：{settings.llm.model}')
    async with create_clients(settings) as clients:
        if args.check_services:
            for name in ('mysql', 'redis'):
                try:
                    print(f'{name}: {await getattr(clients, name).ping()}')
                except Exception as exc:
                    # 仅显示异常类型，避免连接错误中出现认证信息。
                    print(f'{name}: 连接失败 ({type(exc).__name__})')
        if args.chat:
            messages = [{'role': 'user', 'content': '请用一句话介绍你自己'}]
            print(await clients.llm.chat(messages))
            async for part in clients.llm.stream(messages):
                print(part, end='', flush=True)
            print()
        # 本地资料索引：python -m app.offline.ingest
        # 关键词查询：python -m examples.query_client
        # rows = await clients.mysql.fetch_all('SELECT code, name FROM subject WHERE enabled = %s', (1,))
        # await clients.redis.set_json('qa:example', {'answer': '你好'}, ttl=60)


if __name__ == '__main__':
    asyncio.run(main())
