"""七个能力端口（抽象基类）。

核心层（rag/agent/api）只依赖本文件，禁止直接 import pymilvus/openai/langgraph/sqlalchemy。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from app.core.models import AgentResult, AgentState, Chunk, Token


class Embedding(ABC):
    """文本向量化端口。"""

    @property
    @abstractmethod
    def dim(self) -> int:
        """向量维度。"""
        raise NotImplementedError

    @abstractmethod
    def embed(self, texts: List[str]) -> List[List[float]]:
        """批量向量化，返回与输入等长、等维的向量列表。"""
        raise NotImplementedError

    def embed_one(self, text: str) -> List[float]:
        """单条向量化（默认基于 embed 实现）。"""
        vectors = self.embed([text])
        return vectors[0] if vectors else [0.0] * self.dim


class VectorStore(ABC):
    """向量召回端口。"""

    @abstractmethod
    def upsert(self, doc_id: str, chunks: List[Chunk], vectors: List[List[float]]) -> int:
        """写入/替换某文档的向量，返回写入条数。"""
        raise NotImplementedError

    @abstractmethod
    def search(self, vector: List[float], top_k: int) -> List[Tuple[Chunk, float]]:
        """按余弦相似度降序返回至多 top_k 条 (Chunk, score)。"""
        raise NotImplementedError

    @abstractmethod
    def delete(self, doc_id: str) -> int:
        """删除某文档的全部向量，返回删除条数。"""
        raise NotImplementedError

    @abstractmethod
    def size(self) -> int:
        """当前向量总数，用于健康检查。"""
        raise NotImplementedError


class Reranker(ABC):
    """重排端口。"""

    @abstractmethod
    def rerank(
        self,
        query: str,
        candidates: List[Tuple[Chunk, float]],
        top_k: int = 5,
    ) -> List[Tuple[Chunk, float]]:
        """输入召回结果，返回按最终分数降序、长度 <= top_k 的结果。"""
        raise NotImplementedError


class LLM(ABC):
    """生成式模型端口（流式 + 工具选择）。"""

    @abstractmethod
    def stream_answer(
        self,
        query: str,
        chunks: List[Chunk],
        request_id: str = "",
    ) -> AsyncIterator[Token]:
        """逐 token 异步生成答案，禁止一次性聚合返回。"""
        raise NotImplementedError

    @abstractmethod
    async def choose_tool(
        self,
        question: str,
        tools: List[Dict[str, Any]],
        request_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Function Calling：返回 {"name":..., "arguments":{...}} 或 None。"""
        raise NotImplementedError


class DocStore(ABC):
    """文档元数据与原文片段存储端口（幂等）。"""

    @abstractmethod
    def exists(self, doc_id: str, content_hash_value: str) -> bool:
        """同 docId 且内容哈希一致时返回 True（重复入库）。"""
        raise NotImplementedError

    @abstractmethod
    def save(
        self,
        doc_id: str,
        chunks: List[Chunk],
        meta: Dict[str, Any],
        content_hash_value: str,
    ) -> bool:
        """幂等保存；返回 True 表示新写入，False 表示已存在（duplicate）。"""
        raise NotImplementedError

    @abstractmethod
    def get_chunk(self, doc_id: str, chunk_id: str) -> Optional[Chunk]:
        """按复合键取回原文片段（逐字一致），不存在返回 None。"""
        raise NotImplementedError

    @abstractmethod
    def get_doc(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """读取文档元信息。"""
        raise NotImplementedError

    @abstractmethod
    def list_documents(self, limit: int = 100) -> List[Dict[str, Any]]:
        """按入库时间倒序列出文档元信息（最多 limit 条）。"""
        raise NotImplementedError

    @abstractmethod
    def query_select(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """执行白名单 SELECT（绑定参数），返回字典列表。"""
        raise NotImplementedError


class TicketStore(ABC):
    """工单存储端口（以 requestId 幂等）。"""

    @abstractmethod
    def create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """创建工单；同 requestId 重复调用返回同一 ticketId。"""
        raise NotImplementedError


class AgentGraph(ABC):
    """Agent 状态机端口。"""

    @abstractmethod
    def invoke(self, state: AgentState) -> AgentResult:
        """路由 -> 工具调用（失败重试恰 1 次）-> 结果/降级节点。"""
        raise NotImplementedError

    def set_executor(self, executor: Any) -> None:
        """注入工具执行器（默认空实现，子类覆写）。"""
        return None
