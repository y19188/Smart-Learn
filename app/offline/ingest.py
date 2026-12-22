"""本地构建资料关键词索引，不调用阿里云嵌入、重排或 DeepSeek。

python -m app.offline.ingest --data-dir documents/data/ai_data
"""
import argparse
import asyncio
import json
from pathlib import Path

from app.config import load_settings
from app.core.keyword import KeywordIndex


async def run(data_dir=None, settings=None, dry_run=False, force=False, subject=None):
    index = KeywordIndex(settings or load_settings())
    report = await index.refresh(data_dir, subject=subject, dry_run=dry_run, force=force)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not dry_run:
        print(json.dumps(await index.stats(), ensure_ascii=False))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--subject')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--force', action='store_true')
    args = parser.parse_args()
    try:
        asyncio.run(run(args.data_dir, dry_run=args.dry_run, force=args.force, subject=args.subject))
    except (ValueError, FileNotFoundError, ImportError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
