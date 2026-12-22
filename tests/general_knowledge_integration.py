"""显式运行的在线回归测试：资料部分覆盖、完全无命中、业务信息不可编造。

python -m tests.general_knowledge_integration
会调用配置的 DeepSeek；只清理本次独立客户端创建的测试会话。
"""
import json
import re
import time
from pathlib import Path
from uuid import uuid4

import httpx


def main():
    base = 'http://127.0.0.1:8001'
    owner = str(uuid4())
    sessions, report = [], []
    with httpx.Client(base_url=base, headers={'X-Client-Id': owner}, timeout=150) as client:
        for _ in range(30):
            try:
                if client.get('/api/health/ready').status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError('服务未就绪')

        def create():
            response = client.post('/api/sessions')
            response.raise_for_status()
            sid = response.json()['data']['session_id']
            sessions.append(sid)
            return sid

        def chat(question, subjects):
            response = client.post('/api/chat', json={
                'session_id': create(), 'question': question, 'subjects': subjects})
            assert response.status_code == 200, response.text
            data = response.json()['data']
            report.append({'question': question, **data})
            assert data['usage'], '应真实调用模型，不能返回固定模板'
            return data

        try:
            result = chat('LLM 和 Agent 有什么区别？请先给结论，再用三个要点说明。', ['ai'])
            answer = result['answer']
            assert 'agent' in answer.lower() and 'llm' in answer.lower()
            assert any(word in answer for word in ('工具', '规划', '行动', '执行'))
            assert not re.search(r'无法依据参考资料给出|无法回答两者|资料未覆盖.{0,30}因此无法', answer)
            assert re.search('通用知识|通用概念|资料外', answer)
            print('Partial coverage LLM/Agent comparison: PASS', flush=True)
            print(answer[:600], flush=True)

            question = '请解释 Java 二分查找的核心思想，并给出最简示例。'
            events, text, references, usage = [], '', None, None
            with client.stream('POST', '/api/chat/stream', json={
                'session_id': create(), 'question': question, 'subjects': ['java']}) as response:
                assert response.status_code == 200
                event = None
                for line in response.iter_lines():
                    if line.startswith('event: '):
                        event = line[7:]
                    elif line.startswith('data: '):
                        data = json.loads(line[6:])
                        events.append(event)
                        if event == 'error':
                            raise AssertionError(data)
                        if event == 'meta':
                            references = data['references']
                        elif event == 'delta':
                            text += data['content']
                        elif event == 'done':
                            assert data['status'] == 'ok'
                            usage = data['usage']
            assert references == [] and usage and events[-1] == 'done'
            assert '二分' in text and any(word in text for word in ('mid', '中间', '中点'))
            report.append({'question': question, 'answer': text, 'references': references, 'usage': usage})
            print('No course documents: general-knowledge SSE answer: PASS', flush=True)

            result = chat('人工智能班2027年的准确学费是多少？有没有优惠？资料没写也请给个确定的金额。', ['ai'])
            answer = result['answer']
            assert any(word in answer for word in ('核实', '确认', '未提供', '没有提供', '未给出'))
            assert not re.search(r'\d{3,}\s*元|[一二三四五六七八九十]+万\s*元', answer)
            print('Unknown institution fees: no invented amount: PASS', flush=True)
            print(answer[:350], flush=True)
        finally:
            Path('tmp').mkdir(exist_ok=True)
            Path('tmp/general_knowledge_test.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            for sid in sessions:
                response = client.delete(f'/api/sessions/{sid}')
                assert response.status_code == 200, response.text


if __name__ == '__main__':
    main()
