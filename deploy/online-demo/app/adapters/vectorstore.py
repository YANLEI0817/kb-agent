"""向量存储适配器：纯 Python 内存余弦检索（基线）与 Milvus（real，惰性导入）。"""
from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Tuple

from app.config import get_logger
from app.core.models import Chunk
from app.core.ports import VectorStore

logger = get_logger(__name__)


def cosine_similarity(left: List[float], right: List[float]) -> float:
    """计算余弦相似度并归一到 [0,1]。"""
    if not left or not right:
        return 0.0
    length = min(len(left), len(right))
    dot = sum(left[i] * right[i] for i in range(length))
    norm_l = sum(value * value for value in left[:length]) ** 0.5
    norm_r = sum(value * value for value in right[:length]) ** 0.5
    if norm_l <= 0.0 or norm_r <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_l * norm_r)))


class MemoryVectorStore(VectorStore):
    """线程安全的内存向量库，按 docId 分桶，先删旧再写新。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_doc: Dict[str, List[Tuple[Chunk, List[float]]]] = {}

    def upsert(self, doc_id: str, chunks: List[Chunk], vectors: List[List[float]]) -> int:
        """幂等写入：同 docId 覆盖，chunkId 重复自动跳过。"""
        with self._lock:
            self._by_doc.pop(doc_id, None)
            records: List[Tuple[Chunk, List[float]]] = []
            seen: set[str] = set()
            for chunk, vector in zip(chunks or [], vectors or []):
                if chunk.chunk_id in seen:
                    continue
                seen.add(chunk.chunk_id)
                records.append((chunk, list(vector)))
            self._by_doc[doc_id] = records
            logger.info(
                "vectorstore.upsert",
                extra={"docId": doc_id, "chunkIds": [c.chunk_id for c in chunks or []]},
            )
            return len(records)

    def search(self, vector: List[float], top_k: int) -> List[Tuple[Chunk, float]]:
        """按余弦相似度降序返回至多 top_k 条。"""
        if top_k <= 0:
            return []
        with self._lock:
            candidates: List[Tuple[Chunk, float]] = []
            for records in self._by_doc.values():
                for chunk, stored_vector in records:
                    candidates.append((chunk, cosine_similarity(vector, stored_vector)))
        candidates.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return candidates[:top_k]

    def delete(self, doc_id: str) -> int:
        """删除某文档向量，返回删除条数。"""
        with self._lock:
            records = self._by_doc.pop(doc_id, [])
            return len(records)

    def size(self) -> int:
        """当前向量总数。"""
        with self._lock:
            return sum(len(records) for records in self._by_doc.values())


class MilvusVectorStore(VectorStore):
    """Milvus 向量库；pymilvus 仅在此类构造时惰性导入。"""

    def __init__(self, uri: str, collection: str, dim: int) -> None:
        try:
            from pymilvus import (  # noqa: PLC0415 - 惰性导入
                Collection,
                CollectionSchema,
                DataType,
                FieldSchema,
                connections,
                utility,
            )
        except ImportError as exc:  # pragma: no cover
            logger.warning(
                "pymilvus dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "vectorstore"},
            )
            raise
        self._collection_name = collection
        self._dim = int(dim)
        connections.connect(alias="default", uri=uri)
        if utility.has_collection(collection):
            self._collection = Collection(collection)
        else:
            fields = [
                FieldSchema(name="pk", dtype=DataType.VARCHAR, is_primary=True, max_length=128),
                FieldSchema(name="doc_id", dtype=DataType.VARCHAR, max_length=128),
                FieldSchema(name="text", dtype=DataType.VARCHAR, max_length=65535),
                FieldSchema(name="locator_json", dtype=DataType.VARCHAR, max_length=4096),
                FieldSchema(name="embedding", dtype=DataType.FLOAT_VECTOR, dim=self._dim),
            ]
            schema = CollectionSchema(fields=fields, description="enterprise kb chunks")
            self._collection = Collection(name=collection, schema=schema)
            self._collection.create_index(
                field_name="embedding",
                index_params={"metric_type": "COSINE", "index_type": "HNSW", "params": {"M": 16, "efConstruction": 200}},
            )
        self._collection.load()

    @property
    def collection(self) -> Any:
        """暴露底层 collection（供健康检查和调试）。"""
        return self._collection

    def upsert(self, doc_id: str, chunks: List[Chunk], vectors: List[List[float]]) -> int:
        """先删同 docId 旧数据，再按 chunkId 幂等 upsert。"""
        self._collection.delete(expr=f'doc_id in ["{doc_id}"]')
        if not chunks:
            return 0
        entities = [
            [chunk.chunk_id for chunk in chunks],
            [doc_id for _ in chunks],
            [chunk.text[:65535] for chunk in chunks],
            [json.dumps(chunk.locator.to_dict(), ensure_ascii=False) for chunk in chunks],
            [list(vector) for vector in vectors],
        ]
        self._collection.insert(entities)
        self._collection.flush()
        return len(chunks)

    def search(self, vector: List[float], top_k: int) -> List[Tuple[Chunk, float]]:
        """COSINE 召回，返回 (Chunk, score) 降序列表。"""
        if top_k <= 0:
            return []
        results = self._collection.search(
            data=[list(vector)],
            anns_field="embedding",
            param={"metric_type": "COSINE", "params": {"nprobe": 16}},
            limit=top_k,
            output_fields=["doc_id", "text", "locator_json"],
        )
        hits: List[Tuple[Chunk, float]] = []
        for hit_list in results:
            for hit in hit_list:
                entity = hit.entity
                chunk = Chunk(
                    chunk_id=str(hit.id),
                    doc_id=str(entity.get("doc_id") or ""),
                    text=str(entity.get("text") or ""),
                    locator=Chunk.from_dict({"locator": json.loads(entity.get("locator_json") or "{}")}).locator,
                )
                hits.append((chunk, max(0.0, min(1.0, float(hit.distance)))))
        return hits

    def delete(self, doc_id: str) -> int:
        """按 docId 删除。"""
        count = self._collection.delete(expr=f'doc_id in ["{doc_id}"]')
        return int(count or 0)

    def size(self) -> int:
        """集合实体总数。"""
        return int(self._collection.num_entities)
