"""Python 内部 API 的 Pydantic v2 请求/响应模型。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.models import SESSION_ID_PATTERN

MAX_QUESTION_CHARS = 2000
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean_question(value: str) -> str:
    """剔除控制字符；非法控制字符清洗后仍存在则拒绝。"""
    cleaned = _CONTROL_CHARS.sub("", value or "")
    if _CONTROL_CHARS.search(cleaned):
        raise ValueError("question 含非法控制字符")
    return cleaned


class ApiEnvelope(BaseModel):
    """非 SSE 接口统一响应包裹。"""

    model_config = ConfigDict(extra="allow")

    code: str = "OK"
    data: Any = None
    message: str = "ok"


class ChatRequest(BaseModel):
    """I1 内部流式问答请求。"""

    model_config = ConfigDict(extra="forbid")

    question: str
    sessionId: Optional[str] = None
    topK: int = 5
    # 由模型校验器设置：超长截断 / 越界钳制标记
    truncated: bool = False
    clamped: bool = False

    @model_validator(mode="after")
    def apply_limits(self) -> "ChatRequest":
        cleaned = _clean_question(self.question)
        if not cleaned.strip():
            raise ValueError("question 不能为空")
        if len(cleaned) > MAX_QUESTION_CHARS:
            cleaned = cleaned[:MAX_QUESTION_CHARS]
            self.truncated = True
        self.question = cleaned
        if self.sessionId is not None and not SESSION_ID_PATTERN.match(self.sessionId):
            raise ValueError("sessionId 格式不合法")
        raw_top_k = self.topK
        self.topK = max(1, min(20, raw_top_k))
        if self.topK != raw_top_k:
            self.clamped = True
        return self


class IngestRequest(BaseModel):
    """I2 内部入库请求（text 或 documents 批量）。"""

    model_config = ConfigDict(extra="allow")

    docId: Optional[str] = None
    text: Optional[str] = None
    meta: Dict[str, Any] = Field(default_factory=dict)
    documents: Optional[List[Dict[str, Any]]] = None


class RetrieveRequest(BaseModel):
    """I3 内部检索请求。"""

    model_config = ConfigDict(extra="forbid")

    query: str
    topK: int = 5
    clamped: bool = False

    @model_validator(mode="after")
    def apply_limits(self) -> "RetrieveRequest":
        cleaned = _clean_question(self.query)
        if not cleaned.strip():
            raise ValueError("query 不能为空")
        self.query = cleaned
        raw_top_k = self.topK
        self.topK = max(1, min(20, raw_top_k))
        if self.topK != raw_top_k:
            self.clamped = True
        return self


class ChunkResponse(BaseModel):
    """I4 原文片段响应体。"""

    chunkId: str
    docId: str
    text: str
    source: str = ""
    title: str = ""
    locator: Dict[str, Any] = Field(default_factory=dict)


class ParserInfoView(BaseModel):
    """I2 入库响应中的解析可观测信息（DESIGN_INCREMENT §3.3）。

    字段名与 ``ParserInfo.to_dict()`` 的 camelCase 输出逐字一致。
    """

    model_config = ConfigDict(extra="allow")

    format: str = ""
    engine: str = ""
    ocr: bool = False
    pagesProcessed: int = 0
    batches: int = 0
    failedBatches: int = 0
    tableCount: int = 0
    tableAligned: bool = True
    skippedPages: int = 0
    partial: bool = False
    pageCount: int = 0
    batchSize: int = 0
    failures: List[Dict[str, Any]] = Field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: Optional[Dict[str, Any]]) -> Optional["ParserInfoView"]:
        """从 ParserInfo.to_dict() 的结果构造；None 原样返回 None。"""
        if payload is None:
            return None
        return cls.model_validate(payload)


class IngestResultItem(BaseModel):
    """I2 ``data.results[]`` 单项：既有键一个不删，仅追加 ``parserInfo``。"""

    model_config = ConfigDict(extra="allow")

    docId: str = ""
    ok: bool = True
    chunkCount: int = 0
    duplicate: bool = False
    reason: str = ""
    parserInfo: Optional[ParserInfoView] = None


class IngestData(BaseModel):
    """I2 入库响应 ``data``：既有 docId/chunkCount/duplicate/results 不变。"""

    model_config = ConfigDict(extra="allow")

    docId: str = ""
    chunkCount: int = 0
    duplicate: bool = False
    results: List[Dict[str, Any]] = Field(default_factory=list)
    parserInfo: Optional[ParserInfoView] = None


class MemoryView(BaseModel):
    """``/internal/health`` 的 ``details.memory`` 子结构（DESIGN_INCREMENT §3.5）。"""

    model_config = ConfigDict(extra="allow")

    mB: float = 0.0
    limitMb: int = 0
    status: str = "UP"          # UP / DOWN / DISABLED
    monitor: str = "unavailable"  # psutil / unavailable
    percent: float = 0.0


class ParserHealthView(BaseModel):
    """``/internal/health`` 的 ``details.parser`` 子结构。"""

    model_config = ConfigDict(extra="allow")

    pdfEngine: str = ""
    ocr: str = ""
    tableExtract: bool = True
    batchPages: int = 50


class EmbedView(BaseModel):
    """``/internal/health`` 的 ``details.embed`` 子结构。"""

    model_config = ConfigDict(extra="allow")

    maxConcurrent: int = 0
    current: int = 0
    peak: int = 0
    queueTimeouts: int = 0


class HealthDetails(BaseModel):
    """``/internal/health`` 的 ``details`` 汇总。"""

    model_config = ConfigDict(extra="allow")

    memory: Optional[MemoryView] = None
    parser: Optional[ParserHealthView] = None
    embed: Optional[EmbedView] = None


class AgentInvokeRequest(BaseModel):
    """I5 内部 Agent 调用请求。"""

    model_config = ConfigDict(extra="forbid")

    question: str
    sessionId: Optional[str] = None
    # 决策 K：故障注入白名单（仅 ticket_create / db_query / knowledge_retrieve）
    faultInject: Optional[List[str]] = None

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        cleaned = _clean_question(value)
        if not cleaned.strip():
            raise ValueError("question 不能为空")
        return cleaned[:MAX_QUESTION_CHARS]

    @field_validator("sessionId")
    @classmethod
    def validate_session(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not SESSION_ID_PATTERN.match(value):
            raise ValueError("sessionId 格式不合法")
        return value

    @field_validator("faultInject")
    @classmethod
    def validate_fault_inject(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        """仅允许注入已知工具名（决策 K 白名单），并去重保序。

        白名单：``ticket_create`` / ``db_query`` / ``retrieve``（= ``knowledge_retrieve``）
        / ``all``（同时注入全部工具，用于双失败场景）。
        """
        if value is None:
            return None
        allowed = {"ticket_create", "db_query", "retrieve", "knowledge_retrieve", "all"}
        unknown = [item for item in value if item not in allowed]
        if unknown:
            raise ValueError(f"faultInject 含未知工具名: {','.join(unknown)}")
        return list(dict.fromkeys(value))


class AgentInvokeData(BaseModel):
    """I5 Agent 调用响应 ``data``：既有 9 字段不变，追加 4 个新字段。"""

    model_config = ConfigDict(extra="allow")

    route: str = "retrieve"
    answer: str = ""
    result: Any = None
    citationIds: List[str] = Field(default_factory=list)
    degraded: bool = False
    retryCount: int = 0
    toolName: str = ""
    agentCallId: str = ""
    errorCode: str = ""
    # ===== 增量（D3-01 / D3-02）=====
    intentConfidence: float = 0.0
    routingDecision: str = ""
    rerouteCount: int = 0
    totalAttempts: int = 1


class ToolsCallRequest(BaseModel):
    """MCP 工具调用请求。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)


class HealthView(BaseModel):
    """内部健康检查数据。"""

    status: str = "UP"
    mode: str = "memory"
    providers: Dict[str, str] = Field(default_factory=dict)
    adapters: Dict[str, str] = Field(default_factory=dict)
    vectorCount: int = 0
    toolCount: int = 0
    timestamp: str = ""
    # ===== 增量（D2-02/D2-01）：可选子结构，v1 顶层键一个不改 =====
    details: Optional[HealthDetails] = None
