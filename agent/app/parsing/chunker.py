"""分块：默认 512 字符 / 重叠 64，chunkId 严格 {docId}#c{index:04d}。

增量修复 F12（DESIGN_INCREMENT §2.1 / N3）：v1 的 ``chunk()`` 在每个 ``Document``
内把 ``index`` 归零，导致同一 docId 的多个段落产生**重复 chunkId**。
本版新增 ``index_offset`` 参数（默认 0，单文档行为与 v1 **逐字一致**），
``chunk_many()`` 维护跨 Document 的连续计数器，保证 ``{docId}#c{NNNN}`` 全局唯一。
"""
from __future__ import annotations

from typing import List

from app.core.models import Chunk, Document, Locator, content_hash, new_chunk_id


class Chunker:
    """零依赖字符级分块器；中文 1 字符≈1 token（DESIGN U3）。"""

    def chunk(
        self,
        document: Document,
        size: int = 512,
        overlap: int = 64,
        index_offset: int = 0,
    ) -> List[Chunk]:
        """按滑动窗口切分单个 Document。

        Args:
            document: 待切分段落。
            size: 窗口大小（字符）；必须为正整数。
            overlap: 相邻窗口重叠字符数；钳制到 ``[0, size-1]``。
            index_offset: 起始序号偏移；默认 0 时编号与 v1 完全一致（``#c0000`` 起）。

        Returns:
            该 Document 的 Chunk 列表（chunkId 从 ``index_offset`` 起连续递增）。

        Raises:
            ValueError: ``size <= 0``。
        """
        if size <= 0:
            raise ValueError("chunk size 必须为正整数")
        step_overlap = max(0, min(overlap, size - 1))
        step = size - step_overlap
        text = document.text or ""
        if not text:
            return []
        chunks: List[Chunk] = []
        index = max(0, int(index_offset))
        start = 0
        while start < len(text):
            end = min(start + size, len(text))
            piece = text[start:end]
            locator = Locator(
                page=document.locator.page,
                offset=document.locator.offset + start,
                paragraph=document.locator.paragraph,
                start=start,
                end=end,
                # 增量：表格/OCR 定位信息随段落下传到 chunk（非表格段为 None/False）
                table=document.locator.table,
                row=document.locator.row,
                col=document.locator.col,
                ocr=document.locator.ocr,
            )
            chunks.append(
                Chunk(
                    chunk_id=new_chunk_id(document.doc_id, index),
                    doc_id=document.doc_id,
                    text=piece,
                    locator=locator,
                    content_hash=content_hash(piece),
                    source=document.source,
                    title=document.title,
                )
            )
            if end >= len(text):
                break
            start += step
            index += 1
        return chunks

    def chunk_many(
        self,
        documents: List[Document],
        size: int = 512,
        overlap: int = 64,
    ) -> List[Chunk]:
        """切分多个 Document，chunkId 按输入顺序全局连续编号（F12 修复）。

        Args:
            documents: 段落列表（通常来自同一次解析，docId 相同）。
            size: 窗口大小（字符）。
            overlap: 相邻窗口重叠字符数。

        Returns:
            全部 Chunk；``len({c.chunk_id}) == len(chunks)`` 恒成立。
        """
        chunks: List[Chunk] = []
        index_offset = 0
        for document in documents or []:
            part = self.chunk(document, size, overlap, index_offset=index_offset)
            chunks.extend(part)
            index_offset += len(part)
        return chunks
