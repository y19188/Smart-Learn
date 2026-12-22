"""本地 SQLite FTS5/BM25 关键词索引；不调用模型、不生成向量。"""
import asyncio
import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from app.config import PROJECT_ROOT
from app.offline.chunker import build_rows
from app.offline.parser import parse_document


class KeywordIndexError(Exception):
    pass


ALIASES = {'llm': '大语言模型', 'ai': '人工智能', 'nlp': '自然语言处理',
           '大模型': '大语言模型', 'self attention': '自注意力', 'deep learning': '深度学习'}
STOPWORDS = {'什么', '如何', '怎么', '哪些', '请问', '介绍', '简要', '详细', '一下', '这个', '那个'}


def tokenize(text: str, query=False) -> list[str]:
    text = unicodedata.normalize('NFKC', text).lower()
    if query:
        text = re.sub(r'请问|什么是|是什么|有哪些|如何|怎么|请简要|请详细|请介绍|解释一下', ' ', text)
    additions = []
    for key, value in ALIASES.items():
        if re.search(r'(?<![a-z0-9_])' + re.escape(key) + r'(?![a-z0-9_])', text) or value in text:
            additions.extend((key, value))
    terms = []
    for word in re.findall(r'[a-z0-9_]+|[\u3400-\u9fff]+', text + ' ' + ' '.join(additions)):
        if '\u3400' <= word[0] <= '\u9fff':
            pieces = [word[i:i + 2] for i in range(len(word) - 1)] if len(word) > 1 else [word]
            terms.extend(piece for piece in pieces if piece not in STOPWORDS)
        else:
            terms.append(word)
    return list(dict.fromkeys(terms))[:100] if query else terms


class KeywordIndex:
    def __init__(self, settings, path=None):
        self.settings = settings
        value = Path(path or settings.retrieval.keyword_index_path)
        self.path = value if value.is_absolute() else PROJECT_ROOT / value

    @contextmanager
    def _connect(self, write=False):
        if not write and not self.path.is_file():
            raise KeywordIndexError('关键词索引尚未建立，请执行 run.ps1 ingest')
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=10)
        else:
            connection = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _schema(connection):
        connection.executescript('''
            CREATE TABLE IF NOT EXISTS files (
                source TEXT PRIMARY KEY, subject TEXT NOT NULL, signature TEXT NOT NULL, chunks INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES files(source) ON DELETE CASCADE,
                subject TEXT NOT NULL, parent_id TEXT NOT NULL, payload TEXT NOT NULL, tokens TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_chunks_subject ON chunks(subject);
            CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source);
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(tokens,content='chunks',content_rowid='id');
            CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                INSERT INTO chunks_fts(rowid,tokens) VALUES(new.id,new.tokens); END;
            CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts,rowid,tokens) VALUES('delete',old.id,old.tokens); END;
        ''')

    def _refresh(self, data_dir, subject=None, dry_run=False, force=False):
        root = Path(data_dir)
        if not root.is_absolute():
            root = PROJECT_ROOT / root
        if not root.is_dir():
            raise FileNotFoundError(f'资料目录不存在: {root}')
        allowed = self.settings.app.valid_sources
        if subject and subject not in allowed:
            raise ValueError('学科编码无效')
        scope = [root.name[:-5]] if root.name.endswith('_data') and root.name[:-5] in allowed else allowed
        if subject:
            scope = [subject]
        paths = sorted(path for path in root.rglob('*') if path.suffix.lower() in {'.pdf', '.docx'}
                       and not path.name.startswith('~$'))
        if not paths:
            raise ValueError('目录中没有 PDF/DOCX 资料，未修改现有索引')
        existing = {}
        if self.path.is_file():
            with self._connect() as connection:
                existing = {row['source']: dict(row) for row in connection.execute('SELECT * FROM files')}
        prepared, seen, report = [], set(), []
        chunking = {key: getattr(self.settings.retrieval, key) for key in
                    ('parent_chunk_size', 'child_chunk_size', 'chunk_overlap')}
        for path in paths:
            directory = next((parent for parent in path.parents if parent.name.endswith('_data')
                              and parent.name[:-5] in scope), None)
            if directory is None:
                continue
            code = directory.name[:-5]
            source = directory.name + '/' + path.relative_to(directory).as_posix()
            seen.add(source)
            signature = hashlib.sha256(path.read_bytes() + json.dumps(chunking, sort_keys=True).encode()
                                       + b'keyword-pipeline-v1').hexdigest()
            old = existing.get(source)
            if old and old['signature'] == signature and not force and not dry_run:
                report.append({'source': source, 'children': old['chunks'], 'status': 'skipped'})
                continue
            doc_id = hashlib.sha256((source + signature).encode()).hexdigest()
            rows = build_rows(parse_document(path), source, code, doc_id, self.settings)
            prepared.append((source, code, signature, rows))
            report.append({'source': source, 'children': len(rows),
                           'parents': len({row['parent_id'] for row in rows}),
                           'status': 'dry-run' if dry_run else 'indexed'})
        if not seen:
            raise ValueError('没有匹配学科的资料，未修改现有索引')
        if dry_run:
            return report
        # 所有文件先解析成功，再在一次事务中替换；解析失败不破坏已建索引。
        with self._connect(write=True) as connection:
            self._schema(connection)
            connection.execute('BEGIN IMMEDIATE')
            for source, code, signature, rows in prepared:
                connection.execute('DELETE FROM files WHERE source=?', (source,))
                connection.execute('INSERT INTO files VALUES(?,?,?,?)', (source, code, signature, len(rows)))
                for row in rows:
                    tokens = ' '.join(tokenize(row['title'] + '\n' + row['child_text']))
                    connection.execute('INSERT INTO chunks(source,subject,parent_id,payload,tokens) VALUES(?,?,?,?,?)',
                        (source, code, row['parent_id'], json.dumps(row, ensure_ascii=False), tokens))
            for source, old in existing.items():
                if old['subject'] in scope and source not in seen:
                    connection.execute('DELETE FROM files WHERE source=?', (source,))
                    report.append({'source': source, 'status': 'removed', 'children': 0})
        return report

    async def refresh(self, data_dir=None, *, subject=None, dry_run=False, force=False):
        return await asyncio.to_thread(self._refresh, data_dir or self.settings.retrieval.data_dir,
                                       subject, dry_run, force)

    def _search(self, question, subjects, limit):
        terms = tokenize(question, query=True)
        if not terms:
            return []
        expression = ' OR '.join('"' + term.replace('"', '""') + '"' for term in terms)
        params = [expression]
        where = ''
        if subjects:
            where = ' AND c.subject IN (' + ','.join('?' for _ in subjects) + ')'
            params.extend(subjects)
        params.append(limit)
        try:
            with self._connect() as connection:
                rows = connection.execute('SELECT c.payload,bm25(chunks_fts) AS rank FROM chunks_fts '
                    'JOIN chunks c ON c.id=chunks_fts.rowid WHERE chunks_fts MATCH ?' + where +
                    ' ORDER BY rank,c.id LIMIT ?', params).fetchall()
            return [dict(json.loads(row['payload']), score=-float(row['rank'])) for row in rows]
        except sqlite3.DatabaseError as exc:
            raise KeywordIndexError('关键词索引读取失败，请重新构建索引') from exc

    async def search(self, question, subjects=None, limit=10):
        return await asyncio.to_thread(self._search, question, subjects, limit)

    def _stats(self):
        try:
            with self._connect() as connection:
                files = connection.execute('SELECT count(*) FROM files').fetchone()[0]
                chunks, parents = connection.execute('SELECT count(*),count(DISTINCT parent_id) FROM chunks').fetchone()
            return {'method': 'keyword', 'files': files, 'chunks': chunks, 'parents': parents}
        except sqlite3.DatabaseError as exc:
            raise KeywordIndexError('关键词索引状态读取失败') from exc

    async def stats(self):
        return await asyncio.to_thread(self._stats)
