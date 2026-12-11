"""配置读取、提供者推导与结构化日志初始化。

本模块只依赖标准库，确保基线环境（fastapi/uvicorn/pydantic/httpx/PyYAML）可导入。
"""
from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# DESIGN §7.4 要求的结构化日志字段；存在即输出，不存在则省略。
LOG_FIELDS = (
    "requestId",
    "sessionId",
    "docId",
    "chunkIds",
    "mode",
    "degraded",
    "cacheHit",
    "route",
    "toolName",
    "retryCount",
    "latencyMs",
    "errorCode",
    "agentCallId",
    "fallback_reason",
    "duplicate",
    "truncated",
    "clamped",
    "detail",
    # ===== 增量（DESIGN_INCREMENT §5 T-I01）：新增可观测字段 =====
    "intentConfidence",
    "rerouteCount",
    "totalAttempts",
    "faultInject",
    "embedConcurrencyPeak",
    "memoryMb",
    "parserInfo",
)

# 主开关 -> 各能力默认提供者（*_PROVIDER=auto 时使用）
PROVIDER_DEFAULTS: Dict[str, Dict[str, str]] = {
    "embedding": {"memory": "hash", "real": "openai"},
    "vector_store": {"memory": "memory", "real": "milvus"},
    "reranker": {"memory": "rule", "real": "rule"},
    "llm": {"memory": "mock", "real": "openai"},
    "docstore": {"memory": "sqlite", "real": "mysql"},
    "ticketstore": {"memory": "mock", "real": "mysql"},
    "agent_graph": {"memory": "rule", "real": "langgraph"},
}

_PROVIDER_ENV_NAMES: Dict[str, str] = {
    "embedding": "EMBEDDING_PROVIDER",
    "vector_store": "VECTORSTORE_PROVIDER",
    "reranker": "RERANKER_PROVIDER",
    "llm": "LLM_PROVIDER",
    "docstore": "DOCSTORE_PROVIDER",
    "ticketstore": "TICKETSTORE_PROVIDER",
    "agent_graph": "AGENTGRAPH_PROVIDER",
}


class JsonFormatter(logging.Formatter):
    """把日志记录格式化为单行 JSON（ISO 8601 UTC 时间戳）。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in LOG_FIELDS:
            if hasattr(record, name):
                payload[name] = getattr(record, name)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(settings: Optional["Settings"] = None) -> None:
    """初始化根 logger 的 JSON 输出；重复调用幂等。"""
    cfg = settings or get_settings()
    level = getattr(logging, str(cfg.log_level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    # 避免 uvicorn 重载或重复调用时叠加 handler
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))


def get_logger(name: str) -> logging.Logger:
    """获取带 JSON formatter 的模块 logger。"""
    return logging.getLogger(name)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """输出带追踪字段的结构化事件日志。"""
    logger.log(level, event, extra={k: v for k, v in fields.items() if v is not None})


def _env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_list(name: str, default: List[str]) -> List[str]:
    raw = os.environ.get(name)
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _warn_invalid(name: str, raw: Any, default: Any) -> None:
    """非法配置值告警并回退默认值（DESIGN_INCREMENT §2.3「非法值回默认并 warn」）。

    Args:
        name: 环境变量名。
        raw: 用户给出的原始值（可能为任意类型）。
        default: 实际采用的默认值。
    """
    # 直接使用标准 logging，避免依赖 get_settings()（此时配置尚未构造完成）
    logging.getLogger(__name__).warning(
        "config.invalid_value_fallback: %s=%r -> %r", name, raw, default
    )


_TRUE_TOKENS = ("1", "true", "yes", "on", "y", "t")
_FALSE_TOKENS = ("0", "false", "no", "off", "n", "f")


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔环境变量；无法识别时告警并回退默认值。"""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in _TRUE_TOKENS:
        return True
    if value in _FALSE_TOKENS:
        return False
    _warn_invalid(name, raw, default)
    return default


def _env_float(name: str, default: float) -> float:
    """读取浮点环境变量；无法解析时告警并回退默认值。"""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except (TypeError, ValueError):
        _warn_invalid(name, raw, default)
        return default


def _bounded_int(name: str, default: int, minimum: int, maximum: Optional[int] = None) -> int:
    """读取并校验正整数配置；越界/非法时告警并回退默认值。

    Args:
        name: 环境变量名。
        default: 默认值（必须落在 [minimum, maximum] 内）。
        minimum: 允许的最小值。
        maximum: 允许的最大值；None 表示不设上限。

    Returns:
        校验通过（或回退默认）的整数。
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        _warn_invalid(name, raw, default)
        return default
    if value < minimum or (maximum is not None and value > maximum):
        _warn_invalid(name, raw, default)
        return default
    return value


def _clamped_int(name: str, default: int, minimum: int, maximum: int) -> int:
    """读取正整数配置并**钳制**到 ``[minimum, maximum]``（越界告警但不回默认）。

    用于 ``MAX_CONCURRENT_EMBED``：DESIGN_INCREMENT §2.3 特例「0/负 → 1」，
    与通用规则「越界回默认」不同，故单独提供本函数。
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        _warn_invalid(name, raw, default)
        return default
    if value < minimum:
        _warn_invalid(name, raw, minimum)
        return minimum
    if value > maximum:
        _warn_invalid(name, raw, maximum)
        return maximum
    return value


def _bounded_ratio(name: str, default: float) -> float:
    """读取并校验 [0,1] 区间的浮点配置；越界/非法时告警并回退默认值。"""
    value = _env_float(name, default)
    if value < 0.0 or value > 1.0:
        _warn_invalid(name, value, default)
        return default
    return value


def _choice(name: str, default: str, allowed: Tuple[str, ...], fallback: Optional[str] = None) -> str:
    """读取枚举型配置；非法取值回退到 ``fallback``（缺省等于 default）并告警。"""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in allowed:
        return value
    target = fallback if fallback is not None else default
    _warn_invalid(name, raw, target)
    return target


@dataclass
class Settings:
    """从环境变量读取的全局配置单例数据类。"""

    rag_mode: str = "memory"
    embedding_provider: str = "auto"
    vector_store_provider: str = "auto"
    reranker_provider: str = "auto"
    llm_provider: str = "auto"
    docstore_provider: str = "auto"
    ticketstore_provider: str = "auto"
    agent_graph_provider: str = "auto"

    internal_token: str = ""
    auth_secret: str = ""
    agent_base_url: str = "http://127.0.0.1:8001"

    chunk_size: int = 512
    chunk_overlap: int = 64
    agent_max_retries: int = 1
    embedding_dim: int = 256
    max_question_chars: int = 2000
    max_upload_bytes: int = 20 * 1024 * 1024

    parse_formats: List[str] = field(default_factory=lambda: ["txt", "md", "pdf", "docx"])
    mcp_tools_dir: str = "app/mcp/tools"
    mcp_http_allowlist: List[str] = field(
        default_factory=lambda: ["127.0.0.1", "localhost"]
    )
    sql_table_allowlist: List[str] = field(
        default_factory=lambda: ["kb_demo.employees", "employees"]
    )
    sqlite_path: str = "data/kb.sqlite3"

    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    llm_timeout_ms: int = 20000

    milvus_uri: str = "http://127.0.0.1:19530"
    milvus_collection: str = "enterprise_kb"

    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "kb"
    mysql_password: str = ""
    mysql_database: str = "enterprise_kb"

    log_level: str = "INFO"

    # ===== 增量配置（DESIGN_INCREMENT §2.3 / PRD §5，共 17 项 + 1 内部项）=====
    # 解析层（D1）
    batch_pages: int = 50                      # BATCH_PAGES：PDF 每批解析页数
    pdf_parser: str = "auto"                   # PDF_PARSER：auto/pdfplumber/pypdf
    pdf_table_extract: bool = True             # PDF_TABLE_EXTRACT：是否抽取表格
    ocr_enabled: str = "auto"                  # OCR_ENABLED：auto/true/false
    ocr_lang: str = "chi_sim+eng"              # OCR_LANG：tesseract 语言串
    # 资源健壮性（D2）
    max_concurrent_embed: int = 2              # MAX_CONCURRENT_EMBED：向量化并发上限
    embed_queue_timeout_s: int = 30            # EMBED_QUEUE_TIMEOUT_S：排队超时（秒）
    memory_limit_mb: int = 1024                # MEMORY_LIMIT_MB：进程内存软阈值
    memory_check_enabled: bool = True          # MEMORY_CHECK_ENABLED：是否做内存检查
    watchdog_enabled: bool = False             # WATCHDOG_ENABLED：进程级 watchdog
    watchdog_interval_s: int = 10              # WATCHDOG_INTERVAL_S：探活间隔（秒）
    # Agent 决策质量（D3）
    intent_confidence_threshold: float = 0.55  # INTENT_CONFIDENCE_THRESHOLD：低置信回落阈值
    agent_fault_injection_enabled: bool = True  # 内部：/internal/agent/invoke 故障注入开关
    # 评测（D4）
    eval_dataset_path: str = "eval/dataset.jsonl"   # EVAL_DATASET_PATH
    eval_corpus_dir: str = "eval/corpus"            # EVAL_CORPUS_DIR
    eval_report_dir: str = "eval/reports"           # EVAL_REPORT_DIR
    eval_top_k: int = 3                             # EVAL_TOP_K：评测检索 K 值
    eval_token_sample_size: int = 50                # EVAL_TOKEN_SAMPLE_SIZE：token 对比样本量

    @property
    def ocr_requested(self) -> bool:
        """OCR 是否被显式要求启用（``auto`` 交由 OcrAdapter 三重探测决定）。"""
        return self.ocr_enabled in ("auto", "true")

    @property
    def memory_monitor_enabled(self) -> bool:
        """内存监控是否生效：总开关开启且阈值 > 0（``0`` 表示 DISABLED）。"""
        return self.memory_check_enabled and self.memory_limit_mb > 0

    @property
    def is_memory(self) -> bool:
        """当前是否处于零外部依赖的 memory 模式。"""
        return self.rag_mode.strip().lower() == "memory"

    @property
    def mode(self) -> str:
        """对外暴露的模式字段（小写）。"""
        return self.rag_mode.strip().lower()

    def _provider_value(self, key: str) -> str:
        return str(getattr(self, f"{key}_provider", "auto") or "auto").strip().lower()

    def resolve_provider(self, key: str) -> str:
        """解析能力提供者：auto/空 -> 由主开关推导；显式值直接返回。"""
        value = self._provider_value(key)
        if value in ("auto", ""):
            return PROVIDER_DEFAULTS.get(key, {}).get(self.mode, "memory")
        return value

    def providers_snapshot(self) -> Dict[str, str]:
        """返回全部能力的最终提供者，供 /health 核对。"""
        return {key: self.resolve_provider(key) for key in PROVIDER_DEFAULTS}

    @classmethod
    def from_env(cls) -> "Settings":
        """从 os.environ 构造配置。"""
        return cls(
            rag_mode=_env_str("RAG_MODE", "memory").lower(),
            embedding_provider=_env_str("EMBEDDING_PROVIDER", "auto"),
            vector_store_provider=_env_str("VECTORSTORE_PROVIDER", "auto"),
            reranker_provider=_env_str("RERANKER_PROVIDER", "auto"),
            llm_provider=_env_str("LLM_PROVIDER", "auto"),
            docstore_provider=_env_str("DOCSTORE_PROVIDER", "auto"),
            ticketstore_provider=_env_str("TICKETSTORE_PROVIDER", "auto"),
            agent_graph_provider=_env_str("AGENTGRAPH_PROVIDER", "auto"),
            internal_token=_env_str("INTERNAL_TOKEN", ""),
            auth_secret=_env_str("AUTH_SECRET", ""),
            agent_base_url=_env_str("AGENT_BASE_URL", "http://127.0.0.1:8001"),
            chunk_size=_env_int("CHUNK_SIZE", 512),
            chunk_overlap=_env_int("CHUNK_OVERLAP", 64),
            agent_max_retries=_env_int("AGENT_MAX_RETRIES", 1),
            embedding_dim=_env_int("EMBEDDING_DIM", 256),
            parse_formats=_env_list("PARSE_FORMATS", ["txt", "md", "pdf", "docx"]),
            mcp_tools_dir=_env_str("MCP_TOOLS_DIR", "app/mcp/tools"),
            mcp_http_allowlist=_env_list("MCP_HTTP_ALLOWLIST", ["127.0.0.1", "localhost"]),
            sql_table_allowlist=_env_list(
                "SQL_TABLE_ALLOWLIST", ["kb_demo.employees", "employees"]
            ),
            sqlite_path=_env_str("AGENT_SQLITE_PATH", "data/kb.sqlite3"),
            openai_base_url=_env_str("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
            openai_model=_env_str("OPENAI_MODEL", "gpt-4o-mini"),
            openai_embedding_model=_env_str("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
            llm_timeout_ms=_env_int("LLM_TIMEOUT_MS", 20000),
            milvus_uri=_env_str("MILVUS_URI", "http://127.0.0.1:19530"),
            milvus_collection=_env_str("MILVUS_COLLECTION", "enterprise_kb"),
            mysql_host=_env_str("MYSQL_HOST", "127.0.0.1"),
            mysql_port=_env_int("MYSQL_PORT", 3306),
            mysql_user=_env_str("MYSQL_USER", "kb"),
            mysql_password=os.environ.get("MYSQL_PASSWORD", ""),
            mysql_database=_env_str("MYSQL_DATABASE", "enterprise_kb"),
            log_level=_env_str("LOG_LEVEL", "INFO").upper(),
            # ===== 增量：解析层（D1）=====
            batch_pages=_bounded_int("BATCH_PAGES", 50, 1, 500),
            pdf_parser=_choice("PDF_PARSER", "auto", ("auto", "pdfplumber", "pypdf")),
            pdf_table_extract=_env_bool("PDF_TABLE_EXTRACT", True),
            # 非法 OCR_ENABLED 取值按 PRD §5 规则视为 false
            ocr_enabled=_choice("OCR_ENABLED", "auto", ("auto", "true", "false"), fallback="false"),
            ocr_lang=_env_str("OCR_LANG", "chi_sim+eng"),
            # ===== 增量：资源健壮性（D2）=====
            max_concurrent_embed=_clamped_int("MAX_CONCURRENT_EMBED", 2, 1, 16),
            embed_queue_timeout_s=_bounded_int("EMBED_QUEUE_TIMEOUT_S", 30, 1),
            # MEMORY_LIMIT_MB=0 合法（表示关闭监控），故下限取 0
            memory_limit_mb=_bounded_int("MEMORY_LIMIT_MB", 1024, 0),
            memory_check_enabled=_env_bool("MEMORY_CHECK_ENABLED", True),
            watchdog_enabled=_env_bool("WATCHDOG_ENABLED", False),
            watchdog_interval_s=_bounded_int("WATCHDOG_INTERVAL_S", 10, 1),
            # ===== 增量：Agent 决策质量（D3）=====
            intent_confidence_threshold=_bounded_ratio("INTENT_CONFIDENCE_THRESHOLD", 0.55),
            agent_fault_injection_enabled=_env_bool("AGENT_FAULT_INJECTION_ENABLED", True),
            # ===== 增量：评测（D4）=====
            eval_dataset_path=_env_str("EVAL_DATASET_PATH", "eval/dataset.jsonl"),
            eval_corpus_dir=_env_str("EVAL_CORPUS_DIR", "eval/corpus"),
            eval_report_dir=_env_str("EVAL_REPORT_DIR", "eval/reports"),
            eval_top_k=_bounded_int("EVAL_TOP_K", 3, 1, 20),
            eval_token_sample_size=_bounded_int("EVAL_TOKEN_SAMPLE_SIZE", 50, 1),
        )


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """返回配置单例；首次调用时从环境变量加载。"""
    global _settings
    if _settings is None:
        _settings = Settings.from_env()
    return _settings


def reset_settings() -> None:
    """重置配置单例（仅供测试/热切换使用）。"""
    global _settings
    _settings = None
