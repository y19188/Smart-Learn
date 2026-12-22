"""为尚未添加学习资料的项目生成一份本地检索示例。"""
from pathlib import Path

from docx import Document


def main():
    folder = Path(__file__).resolve().parents[1] / 'documents/data/ai_data'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / '入门示例.docx'
    if path.exists():
        print('示例文档已存在，保留原文件。')
        return
    document = Document()
    document.add_heading('什么是大语言模型', level=1)
    document.add_paragraph(
        '大语言模型（LLM）通过训练学习文本中词元之间的关系。给定上文，模型可以预测下一个词元的概率分布。'
        '例如输入“今天下雨了，出门记得带”，模型可能接着输出“伞”。重复这一过程可以写出一段连贯的文字。')
    document.add_heading('如何用检索辅助回答', level=1)
    document.add_paragraph(
        '检索增强生成（RAG）先根据问题查找相关资料，再将命中的段落和原问题一起交给语言模型。'
        '例如询问课程安排时，系统可以先找到对应的教学大纲，回答时注明出处，方便读者核对。')
    document.save(path)
    print(path.name)


if __name__ == '__main__':
    main()
