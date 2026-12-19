"""Python 内部 API：全部 /internal/* 端点（流式/入库/检索/原文/Agent/工具/健康）。

所有端点通过 router 级依赖校验 X-Internal-Token。
非 SSE 响应统一 {code,data,message}；SSE 按 event/data 行协议，不包裹。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from app.config import Settings, get_logger, log_event
from app.core.models import (
    ApiError,
    Chunk,
    ErrorCode,
    content_hash,
    new_doc_id,
    new_request_id,
    new_session_id,
    utc_now,
)
from app.mcp.executor import ToolExecutor
from app.mcp.registry import ToolRegistry
from app.parsing.chunker import Chunker
from app.parsing.parser import Parser
from app.rag.pipeline import RagPipeline
from app.schemas import (
    AgentInvokeRequest,
    ChatRequest,
    IngestRequest,
    RetrieveRequest,
    ToolsCallRequest,
)
from app.security import verify_internal_token

logger = get_logger(__name__)

router = APIRouter(prefix="/internal", dependencies=[Depends(verify_internal_token)])


def _ok(data: Any = None, message: str = "ok", **extra: Any) -> Dict[str, Any]:
    """构造统一响应包裹。"""
    payload: Dict[str, Any] = {"code": "OK", "data": data, "message": message}
    payload.update(extra)
    return payload


def _request_id(request: Request) -> str:
    """从 X-Request-Id 读取追踪 ID；缺失时生成。"""
    return request.headers.get("X-Request-Id") or new_request_id()


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _pipeline(request: Request) -> RagPipeline:
    return request.app.state.pipeline


def _chunker(request: Request) -> Chunker:
    return request.app.state.chunker


def _parser(request: Request) -> Parser:
    return request.app.state.parser


def _registry(request: Request) -> ToolRegistry:
    return request.app.state.registry


def _executor(request: Request) -> ToolExecutor:
    return request.app.state.executor


def _sse(event: str, data: Dict[str, Any]) -> str:
    """生成一行 SSE 事件（event + data）。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _concurrency(request: Request):
    """取并发闸门（lifespan 装配；缺失时惰性兜底，保证可测）。"""
    return request.app.state.concurrency


def _monitor(request: Request):
    """取内存监控（lifespan 装配）。"""
    return request.app.state.monitor


def _embed_with_gate(request: Request, texts: List[str]) -> List[List[float]]:
    """在并发闸门内执行向量化（**同步函数，由 asyncio.to_thread 调度**）。

    排队超时 → 503 ``DEP_UNAVAILABLE`` + ``{queueWaitMs, retryAfterMs}``（E9）。

    Args:
        request: 当前请求（取 app.state 组件）。
        texts: 待向量化文本列表。

    Returns:
        与 ``texts`` 等长的向量列表。

    Raises:
        ApiError: 排队超时（503）。
    """
    settings = _settings(request)
    gate = _concurrency(request)
    acquired, wait_ms = gate.acquire_timed(settings.embed_queue_timeout_s)
    if not acquired:
        raise ApiError(
            ErrorCode.DEP_UNAVAILABLE,
            f"向量化并发已达上限（{gate.limit}），排队 {int(wait_ms)}ms 后超时，请稍后重试",
            status_code=503,
            data={"queueWaitMs": int(wait_ms), "retryAfterMs": 1000},
        )
    try:
        return request.app.state.components["embedding"].embed(texts)
    finally:
        gate.release()


async def _ingest_one(
    request: Request,
    doc_id: str,
    text: str,
    meta: Dict[str, Any],
    data_bytes: Optional[bytes] = None,
    filename: str = "",
) -> Dict[str, Any]:
    """入库单文档（幂等）；返回 results[] 明细项（含增量 parserInfo）。

    重量级入口守卫（DESIGN §3.7 / 决策 D）：
        1. 解析前 ``MemoryMonitor.guard()`` —— 内存超阈值直接 503，不浪费解析开销；
        2. 向量化经 ``ConcurrencyGate`` 串行化/限流，排队超时 503；
        3. 解析与向量化均下放线程池，避免阻塞事件循环。
    """
    settings = _settings(request)
    doc_id = doc_id or new_doc_id()
    parser: Parser = _parser(request)
    # 只拦重量级入口（入库/向量化）；health/retrieve/chat 不拦（E10）
    _monitor(request).guard()
    if data_bytes is not None:
        outcome = await asyncio.to_thread(
            parser.parse_document, data_bytes, filename, doc_id, meta
        )
    else:
        outcome = await asyncio.to_thread(parser.parse_text_document, text, doc_id, meta)
    documents = outcome.documents
    parser_info = outcome.info.to_dict()
    chunks: List[Chunk] = _chunker(request).chunk_many(
        documents, settings.chunk_size, settings.chunk_overlap
    )
    if not chunks:
        raise ApiError(ErrorCode.INVALID_PARAM, "文档内容为空，无法分块")
    fingerprint = content_hash("".join(document.text for document in documents))
    docstore = request.app.state.components["docstore"]

    if docstore.exists(doc_id, fingerprint):
        existing = docstore.get_doc(doc_id) or {}
        if settings.mode == "memory":
            # memory 向量库在进程内，服务重启后向量丢失，而 SQLite 里的文档元数据仍在。
            # 若重复判定直接返回，该文档会永久检索不到；这里幂等补写向量。
            # real 模式下 Milvus 持久化，不触发补写。
            vectors = await asyncio.to_thread(
                _embed_with_gate, request, [chunk.text for chunk in chunks]
            )
            request.app.state.components["vector_store"].upsert(doc_id, chunks, vectors)
        return {
            "docId": doc_id,
            "ok": True,
            "chunkCount": int(existing.get("chunkCount") or len(chunks)),
            "duplicate": True,
            "reason": "",
            "parserInfo": parser_info,
        }

    vectors = await asyncio.to_thread(
        _embed_with_gate, request, [chunk.text for chunk in chunks]
    )
    request.app.state.components["vector_store"].upsert(doc_id, chunks, vectors)
    docstore.save(doc_id, chunks, meta, fingerprint)
    return {
        "docId": doc_id,
        "ok": True,
        "chunkCount": len(chunks),
        "duplicate": False,
        "reason": "",
        "parserInfo": parser_info,
    }


@router.post("/chat/stream")
async def chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    """I1 内部 SSE 流式问答：token* -> citation* -> result（异常 error）。"""
    request_id = _request_id(request)
    settings = _settings(request)
    session_id = payload.sessionId or new_session_id()
    pipeline = _pipeline(request)
    question = payload.question
    top_k = payload.topK

    async def generate():
        started = asyncio.get_event_loop().time()
        try:
            hits = pipeline.retrieve(question, top_k)
            citations = pipeline.build_citations(hits)
            for citation in citations:
                yield _sse("citation", citation.to_dict())
            pieces: List[str] = []
            async for token in pipeline.stream_answer(question, hits, request_id):
                pieces.append(token.delta)
                yield _sse("token", {"delta": token.delta})
            answer = "".join(pieces)
            citation_ids = [citation.citation_id for citation in citations]
            # 增量（D2-04 / E12）：空引用不得静默冒充正常 -> noHits 且 degraded
            no_hits = len(citation_ids) == 0
            result_payload = {
                "answer": answer,
                "citationIds": citation_ids,
                "route": "retrieve",
                "degraded": no_hits,
                "cacheHit": False,
                "truncated": payload.truncated,
                "clamped": payload.clamped,
                "agentCallId": request_id,
                "noHits": no_hits,
            }
            yield _sse("result", result_payload)
            log_event(
                logger,
                "api.chat.stream.done",
                requestId=request_id,
                sessionId=session_id,
                mode=settings.mode,
                route="retrieve",
                degraded=no_hits,
                cacheHit=False,
                truncated=payload.truncated,
                clamped=payload.clamped,
                latencyMs=round((asyncio.get_event_loop().time() - started) * 1000, 2),
            )
        except Exception as exc:  # pragma: no cover - 异常发 SSE error 事件
            logger.exception("api.chat.stream.error")
            yield _sse(
                "error",
                {
                    "code": ErrorCode.INTERNAL.value,
                    "message": "知识库问答处理失败",
                    "requestId": request_id,
                },
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Mode": settings.mode,
            "X-Request-Id": request_id,
        },
    )


@router.post("/ingest")
async def ingest(request: Request) -> JSONResponse:
    """I2 入库：支持 JSON(text/documents) 与 multipart 文件；批量部分成功。"""
    request_id = _request_id(request)
    results: List[Dict[str, Any]] = []
    content_type = request.headers.get("content-type", "")
    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            upload: Optional[UploadFile] = form.get("file")
            if upload is None or not getattr(upload, "filename", ""):
                raise ApiError(ErrorCode.INVALID_PARAM, "缺少上传文件")
            data_bytes = await upload.read()
            if len(data_bytes) > _settings(request).max_upload_bytes:
                raise ApiError(ErrorCode.INVALID_PARAM, "文件超过 20MB 上限", status_code=413)
            meta = {
                "title": str(form.get("title") or Path(upload.filename).stem),
                "source": str(form.get("source") or upload.filename),
            }
            doc_id = str(form.get("docId") or new_doc_id())
            results.append(
                await _ingest_one(
                    request,
                    doc_id,
                    "",
                    meta,
                    data_bytes=data_bytes,
                    filename=upload.filename or "",
                )
            )
        else:
            raw_body = await request.body()
            try:
                payload = IngestRequest.model_validate_json(raw_body or b"{}")
            except Exception as exc:
                raise ApiError(ErrorCode.INVALID_PARAM, f"请求体不合法: {exc}") from exc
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
                        results.append(
                            {
                                "docId": str(item.get("docId") or ""),
                                "ok": False,
                                "chunkCount": 0,
                                "duplicate": False,
                                "reason": exc.code,
                            }
                        )
            else:
                if not (payload.text or "").strip():
                    raise ApiError(ErrorCode.INVALID_PARAM, "text 不能为空")
                results.append(
                    await _ingest_one(
                        request,
                        payload.docId or "",
                        payload.text or "",
                        payload.meta,
                    )
                )
    except ApiError as exc:
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())
    except Exception as exc:  # pragma: no cover
        error = ApiError(ErrorCode.INTERNAL, f"入库失败: {exc}")
        return JSONResponse(status_code=error.status_code, content=error.envelope())

    first = results[0] if results else {}
    data = {
        "docId": first.get("docId", ""),
        "chunkCount": int(first.get("chunkCount") or 0),
        "duplicate": bool(first.get("duplicate", False)),
        "results": results,
        # 增量（DESIGN_INCREMENT §3.6）：顶层取 results[0].parserInfo，既有键一个不删
        "parserInfo": first.get("parserInfo"),
    }
    log_event(
        logger,
        "api.ingest.done",
        requestId=request_id,
        docId=data["docId"],
        mode=_settings(request).mode,
        duplicate=data["duplicate"],
        degraded=any(not item.get("ok", False) for item in results),
        parserInfo=data["parserInfo"],
    )
    return JSONResponse(status_code=200, content=_ok(data))


@router.post("/retrieve")
async def retrieve(payload: RetrieveRequest, request: Request) -> Dict[str, Any]:
    """I3 检索：按 score 降序，条数 <= topK。"""
    hits = _pipeline(request).retrieve(payload.query, payload.topK)
    data = {
        "chunks": [hit.to_dict() for hit in hits],
        "count": len(hits),
        "clamped": payload.clamped,
    }
    log_event(
        logger,
        "api.retrieve.done",
        requestId=_request_id(request),
        mode=_settings(request).mode,
        chunkIds=[hit.chunk.chunk_id for hit in hits],
        latencyMs=0,
    )
    return _ok(data)


@router.get("/docs")
async def list_docs(request: Request, limit: int = 100) -> Dict[str, Any]:
    """列出已入库文档元信息（按入库时间倒序，最多 limit 条）。"""
    store = request.app.state.components["docstore"]
    docs = await asyncio.to_thread(store.list_documents, limit)
    return _ok({"docs": docs, "count": len(docs)})


@router.get("/docs/{doc_id}/chunks/{chunk_id}")
async def get_chunk(doc_id: str, chunk_id: str, request: Request) -> Dict[str, Any]:
    """I4 凭 (docId, chunkId) 取回原文片段（逐字一致）。"""
    chunk = request.app.state.components["docstore"].get_chunk(doc_id, chunk_id)
    if chunk is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "引用 ID 不存在",
            data={"docId": doc_id, "chunkId": chunk_id},
        )
    return _ok(chunk.to_dict())


@router.post("/agent/invoke")
async def agent_invoke(payload: AgentInvokeRequest, request: Request) -> Dict[str, Any]:
    """I5 Agent 工具路由：置信度路由 + 重试 1 次 + reroute 检索 + 降级标记。"""
    from app.core.models import AgentState  # noqa: PLC0415 - 避免模块级循环依赖

    request_id = _request_id(request)
    settings = _settings(request)
    state = AgentState(
        question=payload.question,
        session_id=payload.sessionId or new_session_id(),
        request_id=request_id,
        tools=_registry(request).list_schemas(),
        # 决策 K：仅测试用的故障注入白名单（正常请求不带）
        fault_inject=list(payload.faultInject or []),
    )
    agent = request.app.state.components["agent_graph"]
    result = await asyncio.to_thread(agent.invoke, state)
    data = result.to_dict()
    log_event(
        logger,
        "api.agent.invoke.done",
        requestId=request_id,
        sessionId=state.session_id,
        mode=settings.mode,
        route=result.route,
        toolName=result.tool_name,
        retryCount=result.retry_count,
        rerouteCount=result.reroute_count,
        totalAttempts=result.total_attempts,
        intentConfidence=result.intent_confidence,
        degraded=result.degraded,
        errorCode=result.error_code or None,
        faultInject=",".join(state.fault_inject) or None,
    )
    return _ok(data)


@router.get("/tools/list")
async def tools_list(request: Request) -> Dict[str, Any]:
    """MCP tools/list（不含热加载写操作）。"""
    return _ok(_registry(request).as_tools_list())


@router.post("/tools/reload")
async def tools_reload(request: Request) -> Dict[str, Any]:
    """热加载 YAML 声明；新增 echo_http.yaml 后无需重启。"""
    names = _registry(request).reload()
    return _ok({"tools": names, "count": len(names), "reloadedAt": utc_now()})


@router.post("/tools/call")
async def tools_call(payload: ToolsCallRequest, request: Request) -> Dict[str, Any]:
    """通用 MCP 工具调用入口。"""
    result = await asyncio.to_thread(
        _executor(request).call,
        payload.name,
        payload.arguments,
        {"request_id": _request_id(request)},
    )
    if not result.ok:
        return JSONResponse(
            status_code=404 if result.error_code == ErrorCode.NOT_FOUND.value else 400,
            content={
                "code": result.error_code,
                "data": result.to_dict(),
                "message": result.error,
            },
        )
    return _ok(result.to_dict())


@router.get("/health")
async def health(request: Request) -> Dict[str, Any]:
    """内部健康检查：整体 UP，模式/适配器 + 增量 details（memory/parser/embed）。

    增量（D2-02 / D2-01 / E10）：
        ``details.memory`` 反映内存阈值状态（``status`` 可为 DOWN），但**顶层
        ``status`` 恒 UP**（决策 D：拒绝重量级入口而保持可观测与轻量接口可用）。
    """
    settings = _settings(request)
    components = request.app.state.components
    parser: Parser = _parser(request)
    data = {
        "status": "UP",
        "mode": settings.mode,
        "providers": settings.providers_snapshot(),
        "adapters": {key: type(value).__name__ for key, value in components.items()},
        "vectorCount": components["vector_store"].size(),
        "toolCount": len(_registry(request).names()),
        "timestamp": utc_now(),
        "details": {
            "memory": _monitor(request).status(),
            "parser": parser.describe(),
            "embed": _concurrency(request).snapshot(),
        },
    }
    # 顶层冗余 mode/status，便于运维脚本与 curl 直接核对
    return _ok(data, status="UP", mode=settings.mode)
