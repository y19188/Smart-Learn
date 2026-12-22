import tempfile
import unittest
from pathlib import Path

from app.offline.parser import parse_document


class ParserTests(unittest.TestCase):
    def test_docx_preserves_heading_table_and_body_order(self):
        from docx import Document
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'course.docx'
            document = Document()
            document.add_heading('人工智能课程', level=1)
            document.add_paragraph('表格前的介绍')
            table = document.add_table(rows=1, cols=2)
            table.cell(0, 0).text = '课程'
            table.cell(0, 1).text = '大语言模型'
            document.add_paragraph('表格后的说明')
            document.save(path)
            sections = parse_document(path)
            self.assertEqual(sections[0].title, '人工智能课程')
            text = sections[0].text
            self.assertLess(text.index('表格前'), text.index('课程 | 大语言模型'))
            self.assertLess(text.index('课程 | 大语言模型'), text.index('表格后'))

    def test_pdf_preserves_pages_and_rejects_scanned_only_file(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'knowledge.pdf'
            with pymupdf.open() as document:
                for text in ('First page knowledge', 'Second page knowledge'):
                    page = document.new_page()
                    page.insert_text((72, 72), text)
                document.save(path)
            sections = parse_document(path)
            self.assertEqual([section.page for section in sections], [1, 2])
            self.assertIn('First page', sections[0].text)
            blank = Path(folder) / 'blank.pdf'
            with pymupdf.open() as document:
                document.new_page()
                document.save(blank)
            with self.assertRaisesRegex(ValueError, 'OCR'):
                parse_document(blank)
