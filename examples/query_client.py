"""运行 python -m examples.query_client，或通过 --question 指定问题。"""
import argparse

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--question', default='什么是大语言模型？')
    parser.add_argument('--base-url', default='http://127.0.0.1:8001')
    parser.add_argument('--subject', default='ai')
    args = parser.parse_args()
    response = httpx.post(args.base_url.rstrip('/') + '/api/query',
        json={'question': args.question, 'subjects': [args.subject], 'top_k': 10, 'parent_limit': 3},
        timeout=90)
    response.raise_for_status()
    result = response.json()
    print('问题:', result['question'])
    print('命中父块:', result['count'])
    for index, item in enumerate(result['results'], 1):
        print(f"\n{index}. {item['source']}  页码: {item['page_start']}  关键词得分: {item['score']:.4f}")
        print(item['text'])


if __name__ == '__main__':
    main()
