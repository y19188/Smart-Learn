"""关键词召回子块、合并父块，不调用任何在线检索模型。"""
from app.config import Settings
from app.core.keyword import KeywordIndex


class RetrievalService:
    def __init__(self, settings: Settings, index: KeywordIndex):
        self.settings, self.index = settings, index

    async def query(self, question: str, subjects: list[str] | None = None,
                    top_k: int | None = None, parent_limit: int | None = None) -> list[dict]:
        question = question.strip()
        if not question or len(question) > 2000:
            raise ValueError('问题长度必须为 1 到 2000 字符')
        if subjects and not set(subjects) <= set(self.settings.app.valid_sources):
            raise ValueError('包含不支持的学科')
        count = self.settings.retrieval.retrieval_k if top_k is None else top_k
        parents = self.settings.retrieval.candidate_m if parent_limit is None else parent_limit
        if not 1 <= parents <= count <= 100:
            raise ValueError('要求 1 <= parent_limit <= top_k <= 100')
        hits = await self.index.search(question, subjects, count)
        unique = {}
        for hit in hits:
            if hit['parent_id'] not in unique:
                unique[hit['parent_id']] = dict(parent_id=hit['parent_id'], score=hit['score'],
                    text=hit['parent_text'], source=hit['source'], subject=hit['subject'],
                    title=hit['title'], page_start=hit['page_start'], page_end=hit['page_end'])
        return list(unique.values())[:parents]
