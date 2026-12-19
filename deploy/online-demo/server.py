"""KB Agent 在线演示版 · 单端口服务

把一个「Java 网关 + Python AI 服务」的双服务项目，折成一个 FastAPI 单进程，
供发布沙箱只暴露一个 HTTP 端口的场景使用。

复用关系：
- 后端逻辑（解析、分块、向量召回、重排、Agent 路由、MCP 工具）直接 import
  自同目录 `app/`（拷贝自仓库 `agent/app`），没有重写；
- 本文件只补网关侧最薄的一层对外契约：Token 鉴权、问答缓存、topK 与超长
  截断标记、/api/v1/* 路径与 /actuator/health 结构调整。

与完整双服务版的差异（演示定位，非生产）：
- 只有 memory 模式：向量与缓存都在进程内，重启即清空；
- 没有 Java 网关的限流、熔断、Resilience4j 超时与本地降级服务；
- Token 存在进程内字典里，不支持多副本；
- 默认演示凭据 `demo-app / demo-secret-change-me`，可用环境变量覆盖。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import time
import types
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# 环境变量必须在导入 app.* 之前设置（Settings 首次读取即缓存）。
os.environ.setdefault("RAG_MODE", "memory")
os.environ.setdefault("INTERNAL_TOKEN", "online-demo-internal")
os.environ.setdefault("AGENT_SQLITE_PATH", str(BASE / "data" / "kb.sqlite3"))
os.environ.setdefault("LOG_LEVEL", "WARNING")

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from app.api import (  # noqa: E402
    _ingest_one,
    agent_invoke as internal_agent_invoke,
    chat_stream as internal_chat_stream,
    get_chunk as internal_get_chunk,
    health as internal_health,
    list_docs as internal_list_docs,
    retrieve as internal_retrieve,
    tools_list as internal_tools_list,
    tools_reload as internal_tools_reload,
)
from app.config import get_logger, get_settings, setup_logging  # noqa: E402
from app.core.concurrency import ConcurrencyGate  # noqa: E402
from app.core.factory import build_all  # noqa: E402
from app.core.models import (  # noqa: E402
    ApiError,
    ErrorCode,
    HTTP_STATUS_ERROR_CODE,
    new_request_id,
)
from app.core.monitor import MemoryMonitor  # noqa: E402
from app.core.watchdog import ProcessWatchdog  # noqa: E402
from app.mcp.executor import ToolExecutor  # noqa: E402
from app.mcp.registry import ToolRegistry  # noqa: E402
from app.parsing.chunker import Chunker  # noqa: E402
from app.parsing.parser import Parser  # noqa: E402
from app.rag.pipeline import RagPipeline  # noqa: E402
from app.schemas import AgentInvokeRequest, ChatRequest, IngestRequest, RetrieveRequest  # noqa: E402

STATIC_DIR = BASE / "static"
DATA_DIR = BASE / "data"
SAMPLE_DIR = BASE / "sample"
SAMPLE_DOC_ID = "enterprise-handbook"
SAMPLE_FILENAME = "enterprise-handbook.md"
SAMPLE_TITLE = "星云科技 · 企业管理规章制度汇编（V3.2）"
DATA_DIR.mkdir(parents=True, exist_ok=True)

logger = get_logger("online_demo")


SAMPLE_VERSION_FILE = DATA_DIR / "sample.version"


def _reset_sample_doc(application: FastAPI) -> None:
    """示例文档版本变化时清理旧切片（SQLite 行 + 进程内向量）。"""
    try:
        vector_store = application.state.components["vector_store"]
        if hasattr(vector_store, "delete"):
            vector_store.delete(SAMPLE_DOC_ID)
    except Exception:  # noqa: BLE001
        pass
    try:
        conn = sqlite3.connect(application.state.settings.sqlite_path, timeout=10.0)
        try:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (SAMPLE_DOC_ID,))
            conn.execute("DELETE FROM documents WHERE doc_id = ?", (SAMPLE_DOC_ID,))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("online_demo.sample_reset_failed", extra={"detail": str(exc)})


async def _ensure_sample_kb(application: FastAPI) -> None:
    """启动时写入示例知识库（幂等，按内容摘要感知版本变化）。

    - 已有 SQLite 片段由工厂 _restore_memory_index 复建向量索引，无需每次重灌；
    - 示例文件或解析器变化导致摘要变化时，先清掉旧的示例切片再重建，
      避免发布后仍沿用旧的解析结果。
    """
    sample = SAMPLE_DIR / SAMPLE_FILENAME
    if not sample.exists():
        return
    try:
        digest = hashlib.sha256(sample.read_bytes()).hexdigest()
        try:
            previous = SAMPLE_VERSION_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            previous = ""
        if previous != digest:
            _reset_sample_doc(application)
            try:
                SAMPLE_VERSION_FILE.write_text(digest, encoding="utf-8")
            except OSError:
                pass
        if application.state.components["docstore"].get_doc(SAMPLE_DOC_ID):
            return
        fake_request = types.SimpleNamespace(app=application, headers={})
        await _ingest_one(
            fake_request,
            SAMPLE_DOC_ID,
            "",
            {"title": SAMPLE_TITLE, "source": SAMPLE_FILENAME},
            data_bytes=sample.read_bytes(),
            filename=SAMPLE_FILENAME,
        )
    except Exception as exc:  # noqa: BLE001 - 示例入库失败不阻塞服务启动
        logger.warning("online_demo.sample_seed_failed", extra={"detail": str(exc)})


DEMO_APP_ID = os.environ.get("DEMO_APP_ID", "demo-app")
DEMO_APP_SECRET = os.environ.get("DEMO_APP_SECRET", "demo-secret-change-me")
TOKEN_TTL_S = 3600

ALLOWED_UPLOAD_EXT = {"txt", "md", "pdf", "docx"}

# 进缓存的最少条件：非降级且带引用（与 Java 网关规则一致），避免把
# 「知识库未命中」这类空回答固化进缓存。
CACHE_TTL_S = 600
CACHE_MAX_ENTRIES = 256
_QA_CACHE: Dict[str, Dict[str, Any]] = {}
_KB_VERSION = 0

FALLBACK_ANSWER = "知识库服务暂时不可用，请稍后重试。当前问题未被处理，未产生任何引用。"


# ---------------------------------------------------------------------------
# 启动装配：与 agent/app/main.py 的 lifespan 等价
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(application: FastAPI):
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

    # 已有 SQLite 片段由工厂复建索引，首次运行补充示例手册。
    await _ensure_sample_kb(application)

    yield


app = FastAPI(
    title="KB Agent 在线演示版",
    version="1.0.0",
    description="单端口演示版：完整 RAG + Agent + MCP 链路，memory 模式",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# 异常处理：与内部服务保持同样的 {code,data,message} 包裹
# ---------------------------------------------------------------------------
@app.exception_handler(ApiError)
async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.envelope())


@app.exception_handler(RequestValidationError)
async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"code": ErrorCode.INVALID_PARAM.value, "data": None, "message": "请求参数不合法"},
    )


@app.exception_handler(StarletteHTTPException)
async def _handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = HTTP_STATUS_ERROR_CODE.get(exc.status_code, ErrorCode.INTERNAL.value)
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": code, "data": None, "message": str(exc.detail) if exc.detail else "请求失败"},
    )


@app.exception_handler(Exception)
async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={"code": ErrorCode.INTERNAL.value, "data": None, "message": "服务内部错误"},
    )


# ---------------------------------------------------------------------------
# 鉴权：无状态 HMAC Token
#   - 不依赖进程内字典：多 worker / 进程重启后 token 仍然有效；
#   - 除了标准的 Authorization: Bearer，也接受 X-Access-Token 头、
#     access_token 查询参数和 kba_token Cookie（发布网关可能改写请求头）。
# ---------------------------------------------------------------------------
DEMO_AUTH_SECRET = os.environ.get("DEMO_AUTH_SECRET", "kb-agent-online-demo-auth-secret")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _sign(body: str) -> str:
    return _b64e(hmac.new(DEMO_AUTH_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())


def _issue_token() -> str:
    payload = json.dumps({"sub": DEMO_APP_ID, "exp": int(time.time()) + TOKEN_TTL_S}, separators=(",", ":"))
    body = _b64e(payload.encode("utf-8"))
    return body + "." + _sign(body)


def _token_valid(token: str) -> bool:
    if not token or "." not in token:
        return False
    body, signature = token.split(".", 1)
    if not hmac.compare_digest(signature, _sign(body)):
        return False
    try:
        payload = json.loads(_b64d(body))
    except Exception:
        return False
    return int(payload.get("exp") or 0) > time.time()


def _extract_token(request: Request) -> str:
    # 发布网关会把 Authorization 头替换成平台自己的 Bearer，因此优先读自定义头
    custom = (request.headers.get("x-kb-token") or "").strip()
    if custom:
        return custom
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    alt = (request.headers.get("x-access-token") or "").strip()
    if alt:
        return alt
    from_query = request.query_params.get("access_token")
    if from_query:
        return from_query.strip()
    return (request.cookies.get("kba_token") or "").strip()


@app.middleware("http")
async def _auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path != "/api/v1/auth/token":
        if not _token_valid(_extract_token(request)):
            return JSONResponse(
                status_code=401,
                content={"code": "UNAUTHORIZED", "data": None, "message": "Token 缺失或无效"},
            )
    return await call_next(request)


# ---------------------------------------------------------------------------
# 公共辅助
# ---------------------------------------------------------------------------
def _ok(data: Any = None, message: str = "ok") -> Dict[str, Any]:
    return {"code": "OK", "data": data, "message": message}


def _err(status: int, code: str, message: str, data: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, "data": data, "message": message})


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _parse_sse_block(raw: str) -> Optional[tuple]:
    event = "message"
    data_parts: List[str] = []
    for line in raw.splitlines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_parts.append(line[5:].strip())
    if not data_parts:
        return None
    try:
        return event, json.loads("".join(data_parts))
    except Exception:
        return None


_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)


def _cache_key(question: str, top_k: int) -> str:
    normalised = unicodedata.normalize("NFKC", question or "").lower()
    normalised = _PUNCT_RE.sub("", normalised)
    return hashlib.sha256((normalised + "|" + str(top_k)).encode("utf-8")).hexdigest()


def _split_answer(answer: str, size: int = 8) -> List[str]:
    text = answer or ""
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


# ---------------------------------------------------------------------------
# I6 鉴权
# ---------------------------------------------------------------------------
@app.post("/api/v1/auth/token")
async def auth_token(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err(400, "INVALID_PARAM", "请求体不合法")
    if not isinstance(body, dict):
        return _err(400, "INVALID_PARAM", "请求体不合法")
    app_id = str(body.get("appId") or "")
    secret = str(body.get("secret") or "")
    if app_id != DEMO_APP_ID or secret != DEMO_APP_SECRET:
        return _err(401, "UNAUTHORIZED", "appId 或 secret 不正确")
    return _ok({"accessToken": _issue_token(), "expiresIn": TOKEN_TTL_S})


# ---------------------------------------------------------------------------
# I1 流式问答：契约与 Java 网关一致（citation* → token* → done）
# ---------------------------------------------------------------------------
@app.post("/api/v1/chat/stream")
async def chat_stream_public(request: Request):
    try:
        raw = await request.body()
        body = json.loads(raw or b"{}")
    except Exception:
        return _err(400, "INVALID_PARAM", "请求体不合法")
    if not isinstance(body, dict):
        return _err(400, "INVALID_PARAM", "请求体不合法")
    top_k_raw = body.get("topK")
    try:
        top_k = int(top_k_raw) if top_k_raw is not None else 5
    except (TypeError, ValueError):
        return _err(400, "INVALID_PARAM", "topK 必须是整数")
    try:
        chat_req = ChatRequest(
            question=str(body.get("question") or ""),
            sessionId=body.get("sessionId"),
            topK=top_k,
        )
    except ValidationError:
        return _err(400, "INVALID_PARAM", "问题为空，或 sessionId / topK 不合法")

    request_id = request.headers.get("X-Request-Id") or new_request_id()
    cache_key = f"{_KB_VERSION}:" + _cache_key(chat_req.question, chat_req.topK)

    async def generate() -> AsyncIterator[str]:
        cached = _QA_CACHE.get(cache_key)
        if cached is not None and cached["expireAt"] > time.time():
            for piece in _split_answer(cached["answer"]):
                yield _sse("token", {"delta": piece})
            for citation in cached["citations"]:
                yield _sse("citation", citation)
            payload = dict(cached["done"])
            payload.update({
                "cacheHit": True,
                "truncated": chat_req.truncated,
                "clamped": chat_req.clamped,
                "agentCallId": request_id,
            })
            yield _sse("done", payload)
            return

        try:
            inner = await internal_chat_stream(chat_req, request)
            buffer = ""
            citations: List[Dict[str, Any]] = []
            streamed: List[str] = []
            async for chunk in inner.body_iterator:
                text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)
                buffer += text
                while "\n\n" in buffer:
                    raw_block, buffer = buffer.split("\n\n", 1)
                    block = _parse_sse_block(raw_block)
                    if block is None:
                        continue
                    event, data = block
                    if event == "citation":
                        citations.append(data)
                        yield _sse("citation", data)
                    elif event == "token":
                        streamed.append(str(data.get("delta") or ""))
                        yield _sse("token", data)
                    elif event == "result":
                        payload = dict(data)
                        payload.update({
                            "cacheHit": False,
                            "truncated": chat_req.truncated,
                            "clamped": chat_req.clamped,
                        })
                        if not payload.get("degraded") and payload.get("citationIds"):
                            if len(_QA_CACHE) >= CACHE_MAX_ENTRIES:
                                _QA_CACHE.clear()
                            _QA_CACHE[cache_key] = {
                                "answer": payload.get("answer") or "".join(streamed),
                                "citations": citations,
                                "done": dict(payload),
                                "expireAt": time.time() + CACHE_TTL_S,
                            }
                        yield _sse("done", payload)
                    elif event == "error":
                        yield _sse("error", data)
            if buffer.strip():
                block = _parse_sse_block(buffer)
                if block is not None and block[0] == "error":
                    yield _sse("error", block[1])
        except asyncio.CancelledError:
            raise
        except Exception:
            yield _sse("token", {"delta": FALLBACK_ANSWER})
            yield _sse("done", {
                "answer": FALLBACK_ANSWER,
                "citationIds": [],
                "route": "local_fallback",
                "degraded": True,
                "cacheHit": False,
                "truncated": chat_req.truncated,
                "clamped": chat_req.clamped,
                "agentCallId": request_id,
            })

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# I2 文档入库（JSON / multipart）
# ---------------------------------------------------------------------------
@app.post("/api/v1/docs/ingest")
async def ingest_public(request: Request):
    content_type = (request.headers.get("content-type") or "").lower()
    results: List[Dict[str, Any]] = []

    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            upload = form.get("file")
            if upload is None or not getattr(upload, "filename", ""):
                return _err(400, "INVALID_PARAM", "缺少上传文件")
            filename = str(getattr(upload, "filename", "") or "")
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            if ext not in ALLOWED_UPLOAD_EXT:
                return _err(400, "UNSUPPORTED_FORMAT", f"不支持的文件格式: .{ext}")
            content = await upload.read()
            settings = request.app.state.settings
            if len(content) > settings.max_upload_bytes:
                return _err(413, "PAYLOAD_TOO_LARGE", "文件超过 20MB 上限")
            if not content:
                return _err(400, "INVALID_PARAM", "文件不能为空")

            meta_title = str(form.get("title") or Path(filename).stem)
            meta_source = str(form.get("source") or filename)
            raw_meta = form.get("meta")
            if raw_meta:
                try:
                    parsed = json.loads(str(raw_meta))
                    if isinstance(parsed, dict):
                        if parsed.get("title"):
                            meta_title = str(parsed.get("title"))
                        if parsed.get("source"):
                            meta_source = str(parsed.get("source"))
                except Exception:
                    return _err(400, "INVALID_PARAM", "meta 不是合法 JSON")
            doc_id = str(form.get("docId") or "").strip()
            results.append(
                await _ingest_one(
                    request,
                    doc_id,
                    "",
                    {"title": meta_title, "source": meta_source},
                    data_bytes=content,
                    filename=filename,
                )
            )
        else:
            try:
                payload = IngestRequest.model_validate_json(await request.body() or b"{}")
            except ValidationError:
                return _err(400, "INVALID_PARAM", "请求体不合法")
            documents = payload.documents or []
            if documents:
                for item in documents:
                    try:
                        results.append(
                            await _ingest_one(
                                request,
                                str(item.get("docId") or ""),
                                str(item.get("text") or ""),
                                dict(item.get("meta") or payload.meta),
                            )
                        )
                    except ApiError as exc:
                        results.append({
                            "docId": str(item.get("docId") or ""),
                            "ok": False,
                            "chunkCount": 0,
                            "duplicate": False,
                            "reason": exc.code,
                        })
            else:
                if not (payload.text or "").strip():
                    return _err(400, "INVALID_PARAM", "text 不能为空")
                results.append(
                    await _ingest_one(
                        request,
                        payload.docId or "",
                        payload.text or "",
                        dict(payload.meta or {}),
                    )
                )
    except ApiError as exc:
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())
    except Exception:
        return _err(500, "INTERNAL", "入库失败")

    global _KB_VERSION
    if any(item.get("ok") and not item.get("duplicate") for item in results):
        _KB_VERSION += 1
        _QA_CACHE.clear()
    first = results[0] if results else {}
    data = {
        "docId": first.get("docId", ""),
        "chunkCount": int(first.get("chunkCount") or 0),
        "duplicate": bool(first.get("duplicate", False)),
        "results": results,
        "parserInfo": first.get("parserInfo"),
    }
    return _ok(data)


# ---------------------------------------------------------------------------
# I3 / I4 / docs 列表 / I5 / 工具
# ---------------------------------------------------------------------------
@app.post("/api/v1/retrieve")
async def retrieve_public(request: Request):
    try:
        payload = RetrieveRequest.model_validate_json(await request.body() or b"{}")
    except ValidationError:
        return _err(400, "INVALID_PARAM", "query 不能为空或参数不合法")
    return await internal_retrieve(payload, request)


@app.get("/api/v1/docs")
async def docs_public(request: Request, limit: int = 100):
    return await internal_list_docs(request, limit)


@app.get("/api/v1/docs/{doc_id}/chunks/{chunk_id}")
async def chunk_public(doc_id: str, chunk_id: str, request: Request):
    return await internal_get_chunk(doc_id, chunk_id, request)


@app.post("/api/v1/agent/invoke")
async def agent_public(request: Request):
    try:
        payload = AgentInvokeRequest.model_validate_json(await request.body() or b"{}")
    except ValidationError:
        return _err(400, "INVALID_PARAM", "question 不能为空，或 sessionId / faultInject 不合法")
    return await internal_agent_invoke(payload, request)


@app.get("/api/v1/tools")
async def tools_public(request: Request):
    return await internal_tools_list(request)


@app.post("/api/v1/tools/reload")
async def tools_reload_public(request: Request):
    return await internal_tools_reload(request)


# ---------------------------------------------------------------------------
# I7 健康：/actuator/health 结构与网关一致（控制台直接解析）
# ---------------------------------------------------------------------------
@app.get("/actuator/health")
@app.get("/health")
async def health_public(request: Request):
    inner = await internal_health(request)
    details = (inner.get("data") or {}).get("details") or {}
    return {
        "status": "UP",
        "groups": ["liveness"],
        "components": {
            "kbAgent": {
                "status": "UP",
                "details": {
                    "reachable": True,
                    "status": "UP",
                    "memory": details.get("memory"),
                    "parser": details.get("parser"),
                    "embed": details.get("embed"),
                },
            },
            "ping": {"status": "UP"},
            "ssl": {"status": "UP", "details": {"validChains": [], "invalidChains": []}},
        },
    }


# ---------------------------------------------------------------------------
# 静态控制台
# ---------------------------------------------------------------------------
app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
