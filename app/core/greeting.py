"""纯问候使用模板；混合问题只剥离开头问候。"""
import re

RESPONSES = {
    'greeting': '你好！我是 Smart-Learn 学习助手，有什么学习问题可以帮你？',
    'thanks': '不客气！有其他学习问题，随时问我。',
    'farewell': '再见，祝你学习顺利！',
    'identity': '我是 Smart-Learn 学习助手，可以根据课程资料解答你的学习问题。',
    'capability': '我可以解答人工智能、Java、软件测试、运维和大数据学习问题，支持即时回答与流式回答。',
}
PHRASES = {
    'greeting': {'你好', '您好', 'hi', 'hello', 'hey', '早上好', '晚上好', '下午好', '在吗'},
    'thanks': {'谢谢', '感谢', '辛苦了', '谢谢你', 'thanks', 'thank you'},
    'farewell': {'再见', '拜拜', '晚安', 'bye'},
    'identity': {'你是谁', '你是什么', '你是什么助手'},
    'capability': {'你能做什么', '怎么用', '你有什么功能'},
}


def identify(question: str) -> tuple[str, str]:
    stripped = question.strip()
    normalized = re.sub(r'[\s，。！？,.!?~～]+$', '', stripped).lower()
    for intent, phrases in PHRASES.items():
        if normalized in phrases:
            return intent, stripped
    mixed = re.sub(r'^(?:你好|您好|早上好|下午好|晚上好|(?:hello|hi|hey)(?=\W|$))[\s，。！？,.!?~～]*',
                   '', stripped, flags=re.I).strip()
    return 'qa', mixed or stripped
