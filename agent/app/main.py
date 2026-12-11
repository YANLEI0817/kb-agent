"""FastAPI 应用入口：lifespan 装配、异常处理器、内部路由挂载。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import router as internal_router
from app.config import get_logger, get_settings, setup_logging
from app.core.concurrency import ConcurrencyGate
from app.core.factory import build_all
from app.core.models import ApiError, ErrorCode, HTTP_STATUS_ERROR_CODE
from app.core.monitor import MemoryMonitor
from app.core.watchdog import ProcessWatchdog
from app.mcp.executor import ToolExecutor
from app.mcp.registry import ToolRegistry
from app.parsing.chunker import Chunker
from app.parsing.parser import Parser
from app.rag.pipeline import RagPipeline

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    """启动期装配全部适配器与工具注册表；关闭时释放资源。"""
    settings = get_settings()
    setup_logging(settings)

    registry = ToolRegistry(settings=settings)
    registry.load()
    executor = ToolExecutor(registry, settings=settings)

    components: Dict[str, Any] = build_all(settings, executor=executor)
    pipeline = RagPipeline(
        embedding=components["embedding"],
        vector_store=components["vector_store"],
        reranker=components["reranker"],
        llm=components["llm"],
        settings=settings,
    )
    runtime_context = {
        "pipeline": pipeline,
        "docstore": components["docstore"],
        "ticketstore": components["ticketstore"],
        "vector_store": components["vector_store"],
        "registry": registry,
        "settings": settings,
    }
    executor.bind_context(runtime_context)
    components["agent_graph"].set_executor(executor)

    # ===== 增量（T-I03）：并发闸门 + 内存监控 + （可选）watchdog，均为真实挂载 =====
    concurrency = ConcurrencyGate(
        limit=settings.max_concurrent_embed,
        queue_timeout_s=settings.embed_queue_timeout_s,
        settings=settings,
    )
    monitor = MemoryMonitor(settings)
    watchdog = ProcessWatchdog(settings)

    application.state.settings = settings
    application.state.components = components
    application.state.registry = registry
    application.state.executor = executor
    application.state.pipeline = pipeline
    application.state.parser = Parser(settings)
    application.state.chunker = Chunker()
    application.state.concurrency = concurrency
    application.state.monitor = monitor
    application.state.watchdog = watchdog

    logger.info(
        "app.started",
        extra={
            "mode": settings.mode,
            "toolName": "main",
            "detail": (
                "tools=" + ",".join(registry.names())
                + f" maxConcurrentEmbed={concurrency.limit}"
                + f" queueTimeoutS={concurrency.queue_timeout_s}"
                + f" memoryMonitor={monitor.status()['monitor']}"
                + f" watchdog={watchdog.status()['enabled']}"
            ),
        },
    )
    yield
    logger.info("app.stopped", extra={"mode": settings.mode, "toolName": "main"})


app = FastAPI(
    title="企业知识库 Agent 内部服务",
    version="1.0.0",
    description="Python FastAPI internal service for enterprise KB RAG/Agent/MCP",
    lifespan=lifespan,
)


@app.exception_handler(ApiError)
async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    """业务异常 -> {code,data,message}。"""
    logger.warning(
        "api.error",
        extra={
            "requestId": request.headers.get("X-Request-Id", ""),
            "mode": get_settings().mode,
            "errorCode": exc.code,
            "detail": exc.message,
        },
    )
    return JSONResponse(status_code=exc.status_code, content=exc.envelope())


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Pydantic 校验失败 -> 400 INVALID_PARAM。"""
    # Pydantic 的 ctx 中可能含异常对象，不能直接 JSON 序列化；只保留可序列化字段。
    safe_errors = [
        {
            "loc": list(item.get("loc", [])),
            "msg": str(item.get("msg", "")),
            "type": str(item.get("type", "")),
        }
        for item in exc.errors()
    ]
    error = ApiError(
        ErrorCode.INVALID_PARAM,
        "请求参数不合法",
        status_code=400,
        data={"errors": safe_errors},
    )
    return JSONResponse(status_code=400, content=error.envelope())


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """HTTP 异常（含 401 鉴权、404 路由）-> 统一包裹。"""
    code = HTTP_STATUS_ERROR_CODE.get(exc.status_code, ErrorCode.INTERNAL.value)
    payload = {
        "code": code,
        "data": None,
        "message": str(exc.detail) if exc.detail else "请求失败",
    }
    return JSONResponse(status_code=exc.status_code, content=payload)


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """兜底异常 -> 500 INTERNAL，不暴露堆栈。"""
    logger.exception(
        "api.unexpected",
        extra={
            "requestId": request.headers.get("X-Request-Id", ""),
            "mode": get_settings().mode,
            "errorCode": ErrorCode.INTERNAL.value,
        },
    )
    error = ApiError(ErrorCode.INTERNAL, "服务内部错误")
    return JSONResponse(status_code=500, content=error.envelope())


app.include_router(internal_router)


@app.get("/", include_in_schema=False)
async def root() -> Dict[str, Any]:
    """根路径仅返回服务标识，不含业务数据。"""
    return {
        "service": "kb-agent",
        "mode": get_settings().mode,
        "docs": "/docs",
        "internal": "/internal/*",
    }
