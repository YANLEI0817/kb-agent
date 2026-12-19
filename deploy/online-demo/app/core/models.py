"""核心数据结构、错误码、ID 生成规则（不依赖任何可选库）。"""
from __future__ import annotations

import hashlib
import re
import string
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class ErrorCode(str, Enum):
    """DESIGN §7.2 / PRD §6.2 错误码，两端字符串必须一致。"""

    INVALID_PARAM = "INVALID_PARAM"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL = "INTERNAL"
    DEP_UNAVAILABLE = "DEP_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"


ERROR_HTTP_STATUS: Dict[str, int] = {
    ErrorCode.INVALID_PARAM.value: 400,
    ErrorCode.UNSUPPORTED_FORMAT.value: 400,
    ErrorCode.UNAUTHORIZED.value: 401,
    ErrorCode.FORBIDDEN.value: 403,
    ErrorCode.NOT_FOUND.value: 404,
    ErrorCode.RATE_LIMITED.value: 429,
    ErrorCode.INTERNAL.value: 500,
    ErrorCode.DEP_UNAVAILABLE.value: 503,
    ErrorCode.TIMEOUT.value: 504,
}

HTTP_STATUS_ERROR_CODE: Dict[int, str] = {
    400: ErrorCode.INVALID_PARAM.value,
    401: ErrorCode.UNAUTHORIZED.value,
    403: ErrorCode.FORBIDDEN.value,
    404: ErrorCode.NOT_FOUND.value,
    413: ErrorCode.INVALID_PARAM.value,  # 文件超限单独用 413，错误码归 INVALID_PARAM
    429: ErrorCode.RATE_LIMITED.value,
    500: ErrorCode.INTERNAL.value,
    503: ErrorCode.DEP_UNAVAILABLE.value,
    504: ErrorCode.TIMEOUT.value,
}

_DEFAULT_MESSAGES: Dict[str, str] = {
    ErrorCode.INVALID_PARAM.value: "请求参数不合法",
    ErrorCode.UNSUPPORTED_FORMAT.value: "不支持的文件格式",
    ErrorCode.UNAUTHORIZED.value: "未授权访问",
    ErrorCode.FORBIDDEN.value: "禁止访问该知识库",
    ErrorCode.NOT_FOUND.value: "资源不存在",
    ErrorCode.RATE_LIMITED.value: "请求过于频繁，请稍后重试",
    ErrorCode.INTERNAL.value: "服务内部错误",
    ErrorCode.DEP_UNAVAILABLE.value: "依赖不可用且无降级路径",
    ErrorCode.TIMEOUT.value: "对端服务响应超时",
}


class ApiError(Exception):
    """统一业务异常，由 main.py 的异常处理器转换为 {code,data,message}。"""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str = "",
        status_code: Optional[int] = None,
        data: Any = None,
    ) -> None:
        self.code = code.value if isinstance(code, ErrorCode) else str(code)
        self.status_code = status_code or ERROR_HTTP_STATUS.get(self.code, 500)
        self.message = message or _DEFAULT_MESSAGES.get(self.code, "请求失败")
        self.data = data
        super().__init__(self.message)

    def envelope(self) -> Dict[str, Any]:
        """生成统一响应包裹。"""
        return {"code": self.code, "data": self.data, "message": self.message}


def new_doc_id() -> str:
    """生成 doc_{uuid4hex[:12]}。"""
    return "doc_" + uuid.uuid4().hex[:12]


def new_chunk_id(doc_id: str, index: int) -> str:
    """生成 {docId}#c{index:04d}（index 从 0 起）。"""
    return f"{doc_id}#c{index:04d}"


def new_session_id() -> str:
    """生成 sess_{uuid4hex[:16]}。"""
    return "sess_" + uuid.uuid4().hex[:16]


def new_request_id() -> str:
    """生成 req_{uuid4hex}。"""
    return "req_" + uuid.uuid4().hex


SESSION_ID_PATTERN = re.compile(r"^sess_[0-9a-f]{16}$")


_PUNCT_CHARS = set(string.punctuation) | set(
    "，。！？、；：（）【】《》“”‘’…—～·「」〈〉｛｝％＃＆＊＋－／＼"
)


def normalize_question(question: str) -> str:
    """NFKC + 小写 + 去标点/空白，用于缓存键（Java 侧同语义）。"""
    normalized = unicodedata.normalize("NFKC", question or "").lower()
    stripped = "".join(ch for ch in normalized if ch not in _PUNCT_CHARS)
    return re.sub(r"\s+", "", stripped)


def cache_key(question: str, top_k: int) -> str:
    """生成 qa:{sha256(normalized+'|'+topK)}。"""
    raw = normalize_question(question) + "|" + str(int(top_k))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return "qa:" + digest


def content_hash(text: str) -> str:
    """文档内容哈希（幂等比对用）。"""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def utc_now() -> str:
    """ISO 8601 UTC 时间字符串。"""
    return datetime.now(timezone.utc).isoformat()


def _opt_int(value: Any) -> Optional[int]:
    """把任意输入安全转为 Optional[int]：缺失/空串/非法值一律返回 None，绝不抛异常。

    用于反序列化旧 SQLite ``locator_json``（可能缺字段或含脏值），
    是 Locator.from_dict 向后兼容的关键（DESIGN_INCREMENT §3.2）。
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any, default: int) -> int:
    """把任意输入安全转为 int；缺失/非法值回退 default。"""
    parsed = _opt_int(value)
    return default if parsed is None else parsed


@dataclass
class Locator:
    """段落定位信息：页码、字符偏移、段落序号、文档内起止字符。

    增量字段（DESIGN_INCREMENT §3.2）：
        table/row/col 仅表格行块有值，其余为 None；ocr 标记该块来自 OCR。
    """

    page: int = 1
    offset: int = 0
    paragraph: int = 0
    start: int = 0
    end: int = 0
    # ===== 增量：表格与 OCR 定位（向后兼容，默认 None/False）=====
    table: Optional[int] = None   # 页内表序号（1 起）
    row: Optional[int] = None     # 表内数据行号（1 起，不含表头）
    col: Optional[int] = None     # 本行覆盖列数（= 表头列数，决策 M）
    ocr: bool = False             # 该块是否来自 OCR

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page": self.page,
            "offset": self.offset,
            "paragraph": self.paragraph,
            "start": self.start,
            "end": self.end,
            "table": self.table,
            "row": self.row,
            "col": self.col,
            "ocr": self.ocr,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "Locator":
        """容错反序列化：任何缺失/非法字段都不得抛异常（旧 SQLite 库必须可读）。"""
        payload = data or {}
        return cls(
            # page=0/非法 回退 1，保持 v1 语义
            page=_safe_int(payload.get("page"), 1) or 1,
            offset=_safe_int(payload.get("offset"), 0),
            paragraph=_safe_int(payload.get("paragraph"), 0),
            start=_safe_int(payload.get("start"), 0),
            end=_safe_int(payload.get("end"), 0),
            table=_opt_int(payload.get("table")),
            row=_opt_int(payload.get("row")),
            col=_opt_int(payload.get("col")),
            ocr=bool(payload.get("ocr", False)),
        )


@dataclass
class ParserInfo:
    """解析过程可观测信息（响应契约增量，DESIGN_INCREMENT §3.3）。

    ``to_dict()`` 输出 camelCase，与 PRD §6.2 字段名逐字一致。
    """

    format: str = ""
    engine: str = ""
    ocr: bool = False
    pages_processed: int = 0
    batches: int = 1
    failed_batches: int = 0
    table_count: int = 0
    table_aligned: bool = True
    skipped_pages: int = 0
    partial: bool = False
    page_count: int = 0
    batch_size: int = 0
    failures: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "format": self.format,
            "engine": self.engine,
            "ocr": bool(self.ocr),
            "pagesProcessed": int(self.pages_processed),
            "batches": int(self.batches),
            "failedBatches": int(self.failed_batches),
            "tableCount": int(self.table_count),
            "tableAligned": bool(self.table_aligned),
            "skippedPages": int(self.skipped_pages),
            "partial": bool(self.partial),
            "pageCount": int(self.page_count),
            "batchSize": int(self.batch_size),
            "failures": [dict(item) for item in self.failures],
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ParserInfo":
        """容错反序列化（camelCase 入参，snake_case 亦兼容）。"""
        payload = data or {}
        return cls(
            format=str(payload.get("format") or ""),
            engine=str(payload.get("engine") or ""),
            ocr=bool(payload.get("ocr", False)),
            pages_processed=_safe_int(payload.get("pagesProcessed", payload.get("pages_processed")), 0),
            batches=_safe_int(payload.get("batches"), 1),
            failed_batches=_safe_int(payload.get("failedBatches", payload.get("failed_batches")), 0),
            table_count=_safe_int(payload.get("tableCount", payload.get("table_count")), 0),
            table_aligned=bool(payload.get("tableAligned", payload.get("table_aligned", True))),
            skipped_pages=_safe_int(payload.get("skippedPages", payload.get("skipped_pages")), 0),
            partial=bool(payload.get("partial", False)),
            page_count=_safe_int(payload.get("pageCount", payload.get("page_count")), 0),
            batch_size=_safe_int(payload.get("batchSize", payload.get("batch_size")), 0),
            failures=[dict(item) for item in (payload.get("failures") or [])],
        )


@dataclass
class Document:
    """解析后的文本段落（一个段落对应一个 locator）。"""

    doc_id: str
    text: str
    locator: Locator = field(default_factory=Locator)
    source: str = ""
    title: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "text": self.text,
            "locator": self.locator.to_dict(),
            "source": self.source,
            "title": self.title,
            "meta": self.meta,
        }


@dataclass
class Chunk:
    """分块结果；chunkId 同时作为 citationId。"""

    chunk_id: str
    doc_id: str
    text: str
    locator: Locator = field(default_factory=Locator)
    content_hash: str = ""
    source: str = ""
    title: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunkId": self.chunk_id,
            "docId": self.doc_id,
            "text": self.text,
            "locator": self.locator.to_dict(),
            "contentHash": self.content_hash,
            "source": self.source,
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "Chunk":
        return cls(
            chunk_id=str(payload.get("chunkId") or payload.get("chunk_id") or ""),
            doc_id=str(payload.get("docId") or payload.get("doc_id") or ""),
            text=str(payload.get("text") or ""),
            locator=Locator.from_dict(payload.get("locator")),
            content_hash=str(payload.get("contentHash") or payload.get("content_hash") or ""),
            source=str(payload.get("source") or ""),
            title=str(payload.get("title") or ""),
        )


@dataclass
class Citation:
    """答案引用片段，可跳回原文。"""

    citation_id: str
    text: str
    source: str = ""
    locator: Locator = field(default_factory=Locator)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "citationId": self.citation_id,
            "text": self.text,
            "source": self.source,
            "locator": self.locator.to_dict(),
        }


@dataclass
class ScoredChunk:
    """带相关性分数的检索结果。"""

    chunk: Chunk
    score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        result = self.chunk.to_dict()
        result["score"] = round(max(0.0, min(1.0, self.score)), 4)
        return result


@dataclass
class RagResult:
    """一次 RAG 问答的完整结果。"""

    answer: str = ""
    citations: List[Citation] = field(default_factory=list)
    citation_ids: List[str] = field(default_factory=list)
    route: str = "retrieve"
    degraded: bool = False
    truncated: bool = False
    clamped: bool = False
    cache_hit: bool = False
    agent_call_id: str = ""
    # ===== 增量：空引用诚实标记（D2-04 / E12）=====
    no_hits: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "answer": self.answer,
            "citationIds": list(self.citation_ids),
            "citations": [item.to_dict() for item in self.citations],
            "route": self.route,
            "degraded": self.degraded,
            "cacheHit": self.cache_hit,
            "truncated": self.truncated,
            "clamped": self.clamped,
            "agentCallId": self.agent_call_id,
            "noHits": self.no_hits,
        }


@dataclass
class Token:
    """流式生成的最小增量单元。"""

    delta: str
    index: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {"delta": self.delta, "index": self.index}


@dataclass
class ToolCall:
    """Agent 决定的工具调用。"""

    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    request_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "arguments": self.arguments,
            "requestId": self.request_id,
        }


@dataclass
class ToolResult:
    """工具执行结果（成功/失败统一结构）。"""

    ok: bool = False
    name: str = ""
    data: Any = None
    error: str = ""
    error_code: str = ""
    retry_count: int = 0
    latency_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "name": self.name,
            "data": self.data,
            "error": self.error,
            "errorCode": self.error_code,
            "retryCount": self.retry_count,
            "latencyMs": round(self.latency_ms, 2),
        }


@dataclass
class AgentState:
    """Agent 状态机共享状态（RuleGraphAgent / LangGraphAgent 同构）。"""

    question: str
    session_id: str = ""
    request_id: str = ""
    tools: List[Dict[str, Any]] = field(default_factory=list)
    route: str = ""
    tool_call: Optional[ToolCall] = None
    tool_result: Optional[ToolResult] = None
    retry_count: int = 0
    degraded: bool = False
    answer: str = ""
    citation_ids: List[str] = field(default_factory=list)
    error: str = ""
    # ===== 增量：路由置信度与 reroute 状态（D3-01/D3-02）=====
    reroute_count: int = 0
    total_attempts: int = 0
    intent_confidence: float = 0.0
    routing_decision: str = ""
    fault_inject: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question,
            "sessionId": self.session_id,
            "requestId": self.request_id,
            "tools": self.tools,
            "route": self.route,
            "toolCall": self.tool_call.to_dict() if self.tool_call else None,
            "toolResult": self.tool_result.to_dict() if self.tool_result else None,
            "retryCount": self.retry_count,
            "degraded": self.degraded,
            "answer": self.answer,
            "citationIds": list(self.citation_ids),
            "error": self.error,
            "rerouteCount": self.reroute_count,
            "totalAttempts": self.total_attempts,
            "intentConfidence": self.intent_confidence,
            "routingDecision": self.routing_decision,
            "faultInject": list(self.fault_inject),
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "AgentState":
        return cls(
            question=str(payload.get("question") or ""),
            session_id=str(payload.get("sessionId") or ""),
            request_id=str(payload.get("requestId") or ""),
            tools=list(payload.get("tools") or []),
            route=str(payload.get("route") or ""),
            tool_call=None,
            tool_result=None,
            retry_count=_safe_int(payload.get("retryCount"), 0),
            degraded=bool(payload.get("degraded", False)),
            answer=str(payload.get("answer") or ""),
            citation_ids=list(payload.get("citationIds") or []),
            error=str(payload.get("error") or ""),
            reroute_count=_safe_int(payload.get("rerouteCount"), 0),
            total_attempts=_safe_int(payload.get("totalAttempts"), 0),
            intent_confidence=clamp_score(payload.get("intentConfidence") or 0.0),
            routing_decision=str(payload.get("routingDecision") or ""),
            fault_inject=[str(item) for item in (payload.get("faultInject") or [])],
        )


@dataclass
class AgentResult:
    """Agent 调用最终输出。"""

    route: str = "retrieve"
    answer: str = ""
    result: Any = None
    citation_ids: List[str] = field(default_factory=list)
    degraded: bool = False
    retry_count: int = 0
    tool_name: str = ""
    agent_call_id: str = ""
    error_code: str = ""
    # ===== 增量：路由置信度与 reroute 计量（D3-01/D3-02，retryCount 语义不变）=====
    intent_confidence: float = 0.0
    routing_decision: str = ""
    reroute_count: int = 0
    total_attempts: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "route": self.route,
            "answer": self.answer,
            "result": self.result,
            "citationIds": list(self.citation_ids),
            "degraded": self.degraded,
            "retryCount": self.retry_count,
            "toolName": self.tool_name,
            "agentCallId": self.agent_call_id,
            "errorCode": self.error_code,
            "intentConfidence": clamp_score(self.intent_confidence),
            "routingDecision": self.routing_decision,
            "rerouteCount": int(self.reroute_count),
            "totalAttempts": int(self.total_attempts),
        }


def clamp_score(value: float) -> float:
    """分数归一到 [0,1] 并保留 4 位小数。"""
    return round(max(0.0, min(1.0, float(value))), 4)


def split_tokens(text: str, max_chars: int = 12) -> List[str]:
    """把答案切成逐 token 增量（标点/空白切断，长段再切），供 MockLLM 流式输出。"""
    if not text:
        return []
    raw: List[str] = []
    buffer: List[str] = []
    for char in text:
        buffer.append(char)
        if char in "，。！？、；：,.!?;:\n\t " or len(buffer) >= max_chars:
            piece = "".join(buffer)
            if piece.strip() or piece == "\n":
                raw.append(piece)
            buffer = []
    if buffer:
        raw.append("".join(buffer))
    if len(raw) < 5:
        # 保证至少 5 个增量事件，证明是真流式而非一次聚合
        step = max(1, len(text) // 6)
        raw = [text[i:i + step] for i in range(0, len(text), step)] or [text]
    return raw


def as_tuple_pair(value: Tuple[Chunk, float]) -> Tuple[Chunk, float]:
    """类型辅助：保持 (Chunk, score) 二元组形状。"""
    return value
