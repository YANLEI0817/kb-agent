"""按 RAG_MODE + *_PROVIDER 装配适配器；可选库仅在工厂内惰性导入。

基线环境（未安装 pymilvus/openai/langgraph/sqlalchemy 等）下调用 build_all()
必须成功，返回 HashEmbedding / MemoryVectorStore / RuleReranker / MockLLM /
SQLiteDocStore / MockTicketStore / RuleGraphAgent 七个实例。
"""
from __future__ import annotations

from itertools import groupby
from pathlib import Path
from typing import Any, Dict, Optional

from app import config as config_module
from app.config import Settings, get_logger, get_settings
from app.core.models import ErrorCode
from app.core.ports import AgentGraph, DocStore, Embedding, LLM, Reranker, TicketStore, VectorStore

logger = get_logger(__name__)


def _resolve_data_path(settings: Settings) -> str:
    """相对路径按 agent/ 目录解析（容器内工作目录即 agent/）。"""
    raw = Path(settings.sqlite_path)
    if raw.is_absolute():
        return str(raw)
    agent_root = Path(config_module.__file__).resolve().parent.parent
    return str(agent_root / raw)


def _log_fallback(capability: str, provider: str, reason: str = "missing_dependency") -> None:
    """记录降级日志（DESIGN §7.3 要求 fallback_reason 字段）。"""
    logger.warning(
        "factory.fallback",
        extra={
            "toolName": capability,
            "fallback_reason": reason,
            "errorCode": ErrorCode.DEP_UNAVAILABLE.value,
            "mode": get_settings().mode,
            "detail": f"{capability}: {provider} unavailable, fallback applied",
        },
    )


def build_embedding(settings: Optional[Settings] = None) -> Embedding:
    """装配 Embedding（hash / openai）。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("embedding")
    if provider == "openai":
        try:
            from app.adapters.embedding import OpenAIEmbedding  # noqa: PLC0415

            return OpenAIEmbedding(
                base_url=cfg.openai_base_url,
                api_key=cfg.openai_api_key,
                model=cfg.openai_embedding_model,
                dim=cfg.embedding_dim,
            )
        except ImportError:
            _log_fallback("embedding", provider)
    elif provider != "hash":
        _log_fallback("embedding", provider, reason="unknown_provider")
    from app.adapters.embedding import HashEmbedding  # noqa: PLC0415

    return HashEmbedding(dim=cfg.embedding_dim)


def build_vector_store(settings: Optional[Settings] = None) -> VectorStore:
    """装配 VectorStore（memory / milvus）。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("vector_store")
    if provider == "milvus":
        try:
            from app.adapters.vectorstore import MilvusVectorStore  # noqa: PLC0415

            return MilvusVectorStore(
                uri=cfg.milvus_uri,
                collection=cfg.milvus_collection,
                dim=cfg.embedding_dim,
            )
        except ImportError:
            _log_fallback("vectorstore", provider)
    elif provider != "memory":
        _log_fallback("vectorstore", provider, reason="unknown_provider")
    from app.adapters.vectorstore import MemoryVectorStore  # noqa: PLC0415

    return MemoryVectorStore()


def build_reranker(settings: Optional[Settings] = None) -> Reranker:
    """装配 Reranker（rule / cross_encoder）。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("reranker")
    if provider in ("cross_encoder", "cross-encoder"):
        try:
            from app.adapters.reranker import CrossEncoderReranker  # noqa: PLC0415

            return CrossEncoderReranker("cross-encoder/ms-marco-MiniLM-L-6-v2")
        except ImportError:
            _log_fallback("reranker", provider)
    elif provider != "rule":
        _log_fallback("reranker", provider, reason="unknown_provider")
    from app.adapters.reranker import RuleReranker  # noqa: PLC0415

    return RuleReranker(chunk_size=cfg.chunk_size)


def build_llm(settings: Optional[Settings] = None) -> LLM:
    """装配 LLM（mock / openai）。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("llm")
    if provider == "openai":
        try:
            from app.adapters.llm import OpenAIChatLLM  # noqa: PLC0415

            return OpenAIChatLLM(
                base_url=cfg.openai_base_url,
                api_key=cfg.openai_api_key,
                model=cfg.openai_model,
                timeout_ms=cfg.llm_timeout_ms,
            )
        except ImportError:
            _log_fallback("llm", provider)
    elif provider != "mock":
        _log_fallback("llm", provider, reason="unknown_provider")
    from app.adapters.llm import MockLLM  # noqa: PLC0415

    return MockLLM(min_tokens=5)


def build_docstore(settings: Optional[Settings] = None) -> DocStore:
    """装配 DocStore（sqlite / mysql）。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("docstore")
    if provider == "mysql":
        try:
            from app.adapters.docstore import MySQLDocStore  # noqa: PLC0415

            return MySQLDocStore(
                host=cfg.mysql_host,
                port=cfg.mysql_port,
                user=cfg.mysql_user,
                password=cfg.mysql_password,
                database=cfg.mysql_database,
            )
        except ImportError:
            _log_fallback("docstore", provider)
    elif provider != "sqlite":
        _log_fallback("docstore", provider, reason="unknown_provider")
    from app.adapters.docstore import SQLiteDocStore  # noqa: PLC0415

    return SQLiteDocStore(_resolve_data_path(cfg))


def build_ticketstore(settings: Optional[Settings] = None) -> TicketStore:
    """装配 TicketStore（mock / mysql）。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("ticketstore")
    if provider == "mysql":
        try:
            from app.adapters.docstore import MySQLTicketStore  # noqa: PLC0415

            return MySQLTicketStore(
                host=cfg.mysql_host,
                port=cfg.mysql_port,
                user=cfg.mysql_user,
                password=cfg.mysql_password,
                database=cfg.mysql_database,
            )
        except ImportError:
            _log_fallback("ticketstore", provider)
    elif provider != "mock":
        _log_fallback("ticketstore", provider, reason="unknown_provider")
    from app.adapters.docstore import MockTicketStore  # noqa: PLC0415

    return MockTicketStore(_resolve_data_path(cfg))


def build_agent_graph(
    settings: Optional[Settings] = None,
    executor: Any = None,
) -> AgentGraph:
    """装配 AgentGraph（rule / langgraph），executor 可稍后通过 set_executor 注入。"""
    cfg = settings or get_settings()
    provider = cfg.resolve_provider("agent_graph")
    if provider == "langgraph":
        try:
            # 可选库仅在 factory 内惰性导入（DESIGN §7.3 允许的唯一位置）
            from langgraph.graph import END, StateGraph  # noqa: PLC0415

            from app.agent.graph import LangGraphAgent, RuleGraphAgent, compile_state_graph  # noqa: PLC0415

            rule_agent = RuleGraphAgent(executor=executor, settings=cfg)
            compiled = compile_state_graph(StateGraph, END, rule_agent)
            return LangGraphAgent(executor=executor, settings=cfg, compiled_graph=compiled)
        except ImportError:
            _log_fallback("agentgraph", provider)
    elif provider != "rule":
        _log_fallback("agentgraph", provider, reason="unknown_provider")
    from app.agent.graph import RuleGraphAgent  # noqa: PLC0415

    return RuleGraphAgent(executor=executor, settings=cfg)


def build_all(
    settings: Optional[Settings] = None,
    executor: Any = None,
) -> Dict[str, Any]:
    """一次性装配七个端口实例；键名与 DESIGN §7.5 适配器列表一致。"""
    cfg = settings or get_settings()
    components: Dict[str, Any] = {
        "embedding": build_embedding(cfg),
        "vector_store": build_vector_store(cfg),
        "reranker": build_reranker(cfg),
        "llm": build_llm(cfg),
        "docstore": build_docstore(cfg),
        "ticketstore": build_ticketstore(cfg),
        "agent_graph": build_agent_graph(cfg, executor=executor),
    }
    if cfg.is_memory:
        _restore_memory_index(components)
    logger.info(
        "factory.ready",
        extra={
            "mode": cfg.mode,
            "toolName": "factory",
            "detail": "adapters=" + ",".join(type(value).__name__ for value in components.values()),
        },
    )
    return components


def _restore_memory_index(components: Dict[str, Any]) -> None:
    """仅对纯本地组合使用已保存的原文复建向量，不触发远程模型调用。"""
    from app.adapters.docstore import SQLiteDocStore
    from app.adapters.vectorstore import MemoryVectorStore
    from app.adapters.embedding import HashEmbedding

    docs, vectors, embed = (components[key] for key in ("docstore", "vector_store", "embedding"))
    if not (isinstance(docs, SQLiteDocStore) and isinstance(vectors, MemoryVectorStore)
            and isinstance(embed, HashEmbedding)):
        return
    for doc_id, rows in groupby(docs.stored_chunks(), key=lambda row: row.doc_id):
        chunks = list(rows)
        vectors.upsert(doc_id, chunks, embed.embed([chunk.text for chunk in chunks]))
