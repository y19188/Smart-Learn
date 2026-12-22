"""带标题、页码及父块映射的确定性分块。"""

from app.config import Settings
from app.offline.parser import Section


def split_text(text: str, size: int, overlap: int) -> list[str]:
    if not 0 <= overlap < size:
        raise ValueError('要求 0 <= overlap < size')
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # 优先空行和句末，避免过早切分导致无法向前推进。
            lower = start + max(overlap + 1, size // 2)
            boundaries = [i + 1 for i in range(lower, end) if text[i] in '。！？；.!?;\n']
            if boundaries:
                end = boundaries[-1]
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break
        start = end - overlap
    return chunks


def build_rows(sections: list[Section], source: str, subject: str,
               doc_id: str, settings: Settings) -> list[dict]:
    rows = []
    parent_index = 0
    config = settings.retrieval
    # 页/标题边界独立分块，避免丢失引用位置。
    for section in sections:
        for parent in split_text(section.text, config.parent_chunk_size, config.chunk_overlap):
            for child in split_text(parent, config.child_chunk_size, config.chunk_overlap):
                # 保留短定义；仅过滤没有字母、数字、汉字的片段。
                if not any(character.isalnum() for character in child):
                    continue
                rows.append(dict(subject=subject, doc_id=doc_id,
                    parent_id=f'{doc_id}-p{parent_index}', parent_text=parent, child_text=child,
                    source=source, chunk_index=len(rows), title=section.title,
                    page_start=section.page, page_end=section.page))
            parent_index += 1
    if not rows:
        raise ValueError('文档没有可入库的正文块')
    return rows
