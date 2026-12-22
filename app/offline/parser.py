"""按 PDF 页、DOCX 标题和表格提取正文；扫描件明确报错。"""
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Section:
    text: str
    title: str = ''
    page: int = 0


def clean_text(text: str) -> str:
    text = unicodedata.normalize('NFKC', text).replace('\r\n', '\n').replace('\r', '\n')
    text = ''.join(c for c in text if c in '\n\t' or not unicodedata.category(c).startswith('C'))
    text = re.sub(r'[^\S\n]+', ' ', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def parse_document(path: Path) -> list[Section]:
    sections = []
    if path.suffix.lower() == '.pdf':
        import pymupdf
        with pymupdf.open(path) as document:
            pages = [page.get_text(sort=True) for page in document]
        # 仅移除在多数页面重复的首尾行，不删除正文中的重复知识点。
        from collections import Counter
        edges = Counter()
        for text in pages:
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            edges.update(set(lines[:1] + lines[-1:]))
        repeated = {line for line, count in edges.items() if len(pages) >= 3 and count >= max(3, len(pages) * .6)}
        for number, text in enumerate(pages, 1):
            lines = text.splitlines()
            nonempty = [i for i, line in enumerate(lines) if line.strip()]
            for index in set(nonempty[:1] + nonempty[-1:]):
                if lines[index].strip() in repeated or re.fullmatch(r'\s*\d+\s*', lines[index]):
                    lines[index] = ''
            text = clean_text('\n'.join(lines))
            if text:
                sections.append(Section(text, path.stem, number))
            elif pages[number - 1].strip() == '':
                # 空白页可跳过；整份没有文本时在下方拒绝。
                continue
    elif path.suffix.lower() == '.docx':
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        document = Document(path)
        headings = []
        parts = []

        def flush():
            text = clean_text('\n'.join(parts))
            if text:
                sections.append(Section(text, ' / '.join(headings) or path.stem))
            parts.clear()

        for node in document.element.body.iterchildren():
            if node.tag.endswith('}p'):
                paragraph = Paragraph(node, document)
                text = paragraph.text.strip()
                style = paragraph.style.name if paragraph.style else ''
                match = re.search(r'(?:Heading|标题)\s*(\d+)', style, re.I)
                if match:
                    flush()
                    level = int(match.group(1))
                    headings = headings[:level - 1] + [text]
                if text:
                    parts.append(text)
            elif node.tag.endswith('}tbl'):
                table = Table(node, document)
                for row in table.rows:
                    parts.append(' | '.join(cell.text.strip() for cell in row.cells))
        flush()
    else:
        raise ValueError(f'不支持的文档格式: {path.suffix}')
    if not sections:
        raise ValueError(f'{path.name} 没有可提取文本；扫描件需要先做 OCR')
    return sections
