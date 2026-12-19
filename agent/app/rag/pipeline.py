"""RAG 链路：retrieve -> rerank -> context -> stream generate。"""
from __future__ import annotations

from typing import AsyncIterator, List, Union

from app.config import Settings, get_settings
from app.core.models import Chunk, Citation, RagResult, ScoredChunk, Token, clamp_score
from app.core.ports import Embedding, LLM, Reranker, VectorStore
from app.rag.evidence import supported_hits

ChunkLike = Union[Chunk, ScoredChunk]


class RagPipeline:
    """仅依赖四个端口，不感知 Milvus/OpenAI 等具体实现。"""

    def __init__(
        self,
        embedding: Embedding,
        vector_store: VectorStore,
        reranker: Reranker,
        llm: LLM,
        settings: Settings = None,
    ) -> None:
        self._embedding = embedding
        self._vector_store = vector_store
        self._reranker = reranker
        self._llm = llm
        self._settings = settings or get_settings()

    def retrieve(self, query: str, top_k: int = 5) -> List[ScoredChunk]:
        """向量召回 + 重排；按 score 降序且条数 <= topK。

        增量（D4-05 可复跑）：score 相同时按 ``chunkId`` 升序做**稳定 tie-break**，
        消除哈希向量打分并列导致的顺序抖动，使同一环境重复评测结果完全一致。
        """
        bounded_k = max(1, min(20, int(top_k)))
        vector = self._embedding.embed_one(query)
        candidates = self._vector_store.search(vector, bounded_k * 4)
        ranked = self._reranker.rerank(query, candidates, bounded_k)
        # 端口统一返回 (Chunk, score) 元组；在此归一为 ScoredChunk 供上层消费
        scored = [
            (chunk, clamp_score(score))
            for chunk, score in ranked
        ]
        # 稳定 tie-break：score 降序 -> chunkId 升序（确定性，可复跑）
        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return [ScoredChunk(chunk=chunk, score=score) for chunk, score in scored]

    def answer_context(self, query: str, top_k: int) -> List[ScoredChunk]:
        """先取重排候选，再为哈希基线筛选可用于回答的片段。"""
        if not (self._settings.is_memory and self._settings.resolve_provider("embedding") == "hash"):
            return self.retrieve(query, top_k)
        # 哈希向量在文档多时会把字面不相关片段挤进 top_k；过滤前先扩大候选池，
        # 再从较大池中筛出可回答片段并截回 top_k，避免"全被筛掉"变成无命中。
        pool_size = min(20, max(int(top_k) * 4, 10))
        candidates = self.retrieve(query, pool_size)
        return supported_hits(query, candidates)[:top_k]

    @staticmethod
    def as_chunks(chunks: List[ChunkLike]) -> List[Chunk]:
        """兼容 ScoredChunk / Chunk 两种输入。"""
        return [item.chunk if isinstance(item, ScoredChunk) else item for item in chunks or []]

    def build_citations(self, chunks: List[ChunkLike]) -> List[Citation]:
        """从命中片段构造引用（citationId 即 chunkId）。"""
        result: List[Citation] = []
        for chunk in self.as_chunks(chunks):
            result.append(
                Citation(
                    citation_id=chunk.chunk_id,
                    text=chunk.text,
                    source=chunk.source,
                    locator=chunk.locator,
                )
            )
        return result

    async def stream_answer(
        self,
        query: str,
        chunks: List[ChunkLike],
        request_id: str = "",
    ) -> AsyncIterator[Token]:
        """逐 token 流式生成；本方法本身也是异步生成器。"""
        core_chunks = self.as_chunks(chunks)
        async for token in self._llm.stream_answer(query, core_chunks, request_id):
            yield token

    async def collect_answer(
        self,
        query: str,
        chunks: List[ChunkLike],
        request_id: str = "",
    ) -> str:
        """把流聚合为完整答案（仅用于 result 事件，不用于 SSE token 输出）。"""
        parts: List[str] = []
        async for token in self.stream_answer(query, chunks, request_id):
            parts.append(token.delta)
        return "".join(parts)

    def empty_result(self, **overrides: object) -> RagResult:
        """构造带默认值的 RAG 结果（供 API 层填充标记）。"""
        result = RagResult()
        for key, value in overrides.items():
            if hasattr(result, key):
                setattr(result, key, value)
        return result
