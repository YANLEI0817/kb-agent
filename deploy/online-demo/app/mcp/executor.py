"""MCP 工具执行器：按 exec.type ∈ {internal,http,sql,mcp} 数据驱动分发。"""
from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx

from app.adapters.docstore import validate_select_sql
from app.config import Settings, get_logger, get_settings
from app.core.models import ErrorCode, ToolResult
from app.mcp.registry import ToolRegistry

logger = get_logger(__name__)

_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ToolExecutor:
    """通用工具执行器；不感知具体业务工具，全部由 YAML 声明驱动。"""

    def __init__(
        self,
        registry: ToolRegistry,
        context: Optional[Dict[str, Any]] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self._registry = registry
        self._context: Dict[str, Any] = dict(context or {})
        self._settings = settings or get_settings()

    def bind_context(self, context: Dict[str, Any]) -> None:
        """补充运行时依赖（pipeline / docstore / ticketstore 等）。"""
        self._context.update(context)

    def _substitute(self, template: str, args: Dict[str, Any], context: Dict[str, Any]) -> str:
        """替换 ${ENV_VAR} 与 ${参数}；参数优先于环境变量。"""
        values: Dict[str, str] = {key: str(value) for key, value in os.environ.items()}
        values.update({key: str(value) for key, value in (args or {}).items()})
        return _PLACEHOLDER_RE.sub(lambda match: values.get(match.group(1), ""), template or "")

    def call(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ToolResult:
        """根据声明分发执行，统一超时、耗时统计与错误码。"""
        args = dict(arguments or {})
        runtime = dict(self._context)
        runtime.update(context or {})
        spec = self._registry.get(name)
        started = time.perf_counter()
        if spec is None:
            return ToolResult(
                ok=False,
                name=name,
                error=f"tool not found: {name}",
                error_code=ErrorCode.NOT_FOUND.value,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        exec_type = str(spec.exec_config.get("type") or "")
        dispatch = {
            "internal": self._dispatch_internal,
            "http": self._dispatch_http,
            "sql": self._dispatch_sql,
            "mcp": self._dispatch_mcp,
        }
        handler = dispatch.get(exec_type)
        if handler is None:
            return ToolResult(
                ok=False,
                name=name,
                error=f"unsupported exec type: {exec_type}",
                error_code=ErrorCode.INVALID_PARAM.value,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        try:
            data = handler(spec.exec_config, args, runtime)
            result = ToolResult(
                ok=True,
                name=name,
                data=data,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        except ValueError as exc:
            result = ToolResult(
                ok=False,
                name=name,
                error=str(exc),
                error_code=ErrorCode.FORBIDDEN.value if "白名单" in str(exc) else ErrorCode.INVALID_PARAM.value,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        except httpx.TimeoutException as exc:
            result = ToolResult(
                ok=False,
                name=name,
                error=f"tool timeout: {exc}",
                error_code=ErrorCode.TIMEOUT.value,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        except Exception as exc:
            result = ToolResult(
                ok=False,
                name=name,
                error=str(exc),
                error_code=ErrorCode.DEP_UNAVAILABLE.value,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        logger.info(
            "mcp.tool.call",
            extra={
                "requestId": runtime.get("request_id", ""),
                "sessionId": runtime.get("session_id", ""),
                "toolName": name,
                "errorCode": result.error_code if not result.ok else None,
                "latencyMs": result.latency_ms,
                "degraded": not result.ok,
            },
        )
        return result

    def _dispatch_internal(
        self,
        exec_config: Dict[str, Any],
        args: Dict[str, Any],
        context: Dict[str, Any],
    ) -> Any:
        """分发内部能力表（rag.pipeline.retrieve / ticketstore.create）。"""
        target = str(exec_config.get("target") or "")
        if target == "rag.pipeline.retrieve":
            pipeline = context.get("pipeline")
            if pipeline is None:
                raise RuntimeError("pipeline 未就绪，无法执行 rag.pipeline.retrieve")
            hits = pipeline.retrieve(
                str(args.get("query") or ""),
                max(1, min(20, int(args.get("topK", 5)))),
            )
            return [hit.to_dict() for hit in hits]
        if target == "ticketstore.create":
            store = context.get("ticketstore")
            if store is None:
                raise RuntimeError("ticketstore 未就绪，无法执行 ticketstore.create")
            payload = dict(args)
            payload.setdefault("requestId", context.get("request_id") or "")
            return store.create(payload)
        raise ValueError(f"未知内部能力: {target}")

    def _dispatch_http(
        self,
        exec_config: Dict[str, Any],
        args: Dict[str, Any],
        context: Dict[str, Any],
    ) -> Any:
        """HTTP 工具：主机白名单 + 环境/参数占位替换 + 超时。"""
        url = self._substitute(str(exec_config.get("url") or ""), args, context)
        parsed = urlparse(url)
        allowlist = {host.strip().lower() for host in self._settings.mcp_http_allowlist}
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in allowlist:
            raise ValueError(f"HTTP 目标主机不在白名单: {parsed.hostname}")
        method = str(exec_config.get("method") or "GET").upper()
        template = str(exec_config.get("bodyTemplate") or "")
        body = self._substitute(template, args, context) if template else None
        timeout_ms = int(exec_config.get("timeoutMs") or 3000)
        headers = {"Content-Type": "application/json"}
        with httpx.Client(timeout=max(0.1, timeout_ms / 1000.0), follow_redirects=False) as client:
            response = client.request(method, url, content=body, headers=headers)
            response.raise_for_status()
            try:
                return response.json()
            except ValueError:
                return {"text": response.text}

    def _dispatch_sql(
        self,
        exec_config: Dict[str, Any],
        args: Dict[str, Any],
        context: Dict[str, Any],
    ) -> Any:
        """SQL 工具：仅白名单 SELECT + 绑定参数。"""
        template = str(
            exec_config.get("target") or exec_config.get("sqlTemplate") or ""
        )
        statement = validate_select_sql(template, self._settings.sql_table_allowlist)
        params = dict(args.get("params") or args)
        store = context.get("docstore")
        if store is None:
            raise RuntimeError("docstore 未就绪，无法执行 SQL 工具")
        try:
            return store.query_select(statement, params)
        except TypeError:
            # MySQLDocStore 使用位置参数绑定，按 SQL 中占位顺序传入
            names = re.findall(r":([A-Za-z_][A-Za-z0-9_]*)", statement)
            positional = {name: params.get(name) for name in names}
            return store.query_select(statement, positional)

    def _dispatch_mcp(
        self,
        exec_config: Dict[str, Any],
        args: Dict[str, Any],
        context: Dict[str, Any],
    ) -> Any:
        """外部 MCP Server 工具：从 context.mcp_clients 取客户端，未配置则失败。"""
        target = str(exec_config.get("target") or "")
        client = (context.get("mcp_clients") or {}).get(target)
        if client is None:
            raise RuntimeError(f"MCP 客户端未配置: {target}")
        return client.call_tool(target, args)
