"""Embedding 适配器：确定性 n-gram 哈希（基线）与 OpenAI-compatible（real，惰性导入）。"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List

from app.config import get_logger
from app.core.ports import Embedding

logger = get_logger(__name__)

_WORD_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]")


class HashEmbedding(Embedding):
    """零依赖、确定性字符级 + 词级 n-gram 哈希向量。

    使用 blake2b（而非内置 hash，后者进程间随机）保证同文本字节级一致。
    """

    def __init__(self, dim: int = 256, n_gram: tuple[int, ...] = (2, 3)) -> None:
        self._dim = max(8, int(dim))
        self._n_gram = tuple(n for n in n_gram if n > 0) or (2, 3)

    @property
    def dim(self) -> int:
        return self._dim

    def _features(self, text: str) -> Dict[str, float]:
        """生成 n-gram 特征及权重。"""
        lowered = (text or "").lower()
        tokens = _WORD_RE.findall(lowered)
        features: Dict[str, float] = {}
        # 词级特征：中文单字与英文单词
        for token in tokens:
            key = "w:" + token
            features[key] = features.get(key, 0.0) + 1.0
        # 字符级 bi/tri-gram（跨 token 也保留连续字符）
        compact = re.sub(r"\s+", "", lowered)
        for n in self._n_gram:
            for i in range(max(0, len(compact) - n + 1)):
                key = f"c{n}:" + compact[i:i + n]
                features[key] = features.get(key, 0.0) + 1.0
        return features

    def embed(self, texts: List[str]) -> List[List[float]]:
        """批量向量化；空文本返回全零向量。"""
        return [self.embed_one(text) for text in (texts or [])]

    def embed_one(self, text: str) -> List[float]:
        """单文本向量化（L2 归一化，确定性）。"""
        vector = [0.0] * self._dim
        features = self._features(text)
        if not features:
            return vector
        for feature, weight in features.items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
            index = int.from_bytes(digest[:8], "big") % self._dim
            sign = 1.0 if digest[8] % 2 == 0 else -1.0
            vector[index] += sign * weight
        norm = sum(value * value for value in vector) ** 0.5
        if norm > 0.0:
            vector = [value / norm for value in vector]
        return vector


class OpenAIEmbedding(Embedding):
    """OpenAI-compatible Embedding；openai 包仅在此类构造时惰性导入。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        dim: int = 256,
    ) -> None:
        try:
            from openai import OpenAI  # noqa: PLC0415 - 惰性导入，缺失时由工厂降级
        except ImportError as exc:  # pragma: no cover - 依赖存在时不触发
            logger.warning(
                "openai embedding dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "embedding"},
            )
            raise
        self._client = OpenAI(base_url=base_url, api_key=api_key or "EMPTY", timeout=30.0)
        self._model = model
        self._dim = int(dim)

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: List[str]) -> List[List[float]]:
        """调用 OpenAI-compatible embeddings 接口。"""
        if not texts:
            return []
        response = self._client.embeddings.create(model=self._model, input=list(texts))
        ordered: List[List[float]] = [[] for _ in texts]
        for item in response.data:
            if 0 <= item.index < len(ordered):
                ordered[item.index] = list(item.embedding)
        if ordered and ordered[0]:
            self._dim = len(ordered[0])
        return ordered
