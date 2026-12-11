"""重排适配器：规则打分（基线）与 Cross-Encoder（real 可选，惰性导入）。"""
from __future__ import annotations

import math
import re
from typing import List, Tuple

from app.config import get_logger, get_settings
from app.core.models import Chunk, clamp_score
from app.core.ports import Reranker

logger = get_logger(__name__)

_WORD_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{1,2}")


class RuleReranker(Reranker):
    """score = 0.6·词命中率 + 0.3·位置衰减 + 0.1·长度归一。"""

    def __init__(self, chunk_size: int = 512) -> None:
        self._chunk_size = max(1, chunk_size)

    def _query_terms(self, query: str) -> List[str]:
        terms = [term.lower() for term in _WORD_RE.findall(query or "")]
        return terms or list((query or "").lower())

    def score(self, query: str, chunk: Chunk, rank: int) -> float:
        """计算单个候选的规则分。"""
        terms = self._query_terms(query)
        text = (chunk.text or "").lower()
        if not terms or not text:
            return 0.0
        hits = sum(1 for term in terms if term in text)
        hit_rate = hits / len(terms)
        position_decay = 1.0 / (1.0 + max(0, rank) * 0.1)
        length_norm = min(1.0, len(chunk.text) / self._chunk_size)
        raw = 0.6 * hit_rate + 0.3 * position_decay + 0.1 * length_norm
        return clamp_score(raw)

    def rerank(
        self,
        query: str,
        candidates: List[Tuple[Chunk, float]],
        top_k: int = 5,
    ) -> List[Tuple[Chunk, float]]:
        """规则分与向量基础分融合，降序截断至 top_k。"""
        if top_k <= 0 or not candidates:
            return []
        scored: List[Tuple[Chunk, float]] = []
        for rank, (chunk, base_score) in enumerate(candidates):
            rule_score = self.score(query, chunk, rank)
            final = clamp_score(0.7 * rule_score + 0.3 * clamp_score(base_score))
            scored.append((chunk, final))
        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return scored[:top_k]


class CrossEncoderReranker(Reranker):
    """Cross-Encoder 重排；sentence_transformers 仅在此类构造时惰性导入。"""

    def __init__(self, model_name: str) -> None:
        try:
            from sentence_transformers import CrossEncoder  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover
            logger.warning(
                "sentence-transformers dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "reranker"},
            )
            raise
        self._model = CrossEncoder(model_name)

    def rerank(
        self,
        query: str,
        candidates: List[Tuple[Chunk, float]],
        top_k: int = 5,
    ) -> List[Tuple[Chunk, float]]:
        """Cross-Encoder 打分 + sigmoid 归一。"""
        if top_k <= 0 or not candidates:
            return []
        pairs = [(query, chunk.text) for chunk, _ in candidates]
        try:
            raw_scores = self._model.predict(pairs)
            scored = [
                (chunk, clamp_score(1.0 / (1.0 + math.exp(-float(raw_scores[i])))))
                for i, (chunk, _) in enumerate(candidates)
            ]
        except Exception:  # pragma: no cover - 模型异常时退回规则分
            fallback = RuleReranker(get_settings().chunk_size)
            return fallback.rerank(query, candidates, top_k)
        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return scored[:top_k]
