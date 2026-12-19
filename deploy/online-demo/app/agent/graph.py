"""Agent 编排：RuleGraphAgent（基线）与 LangGraphAgent（real），同构状态机。

增量（DESIGN_INCREMENT §5 T-I04）：
    * 路由输出置信度（``IntentScorer``），低置信回落知识检索（D3-01）；
    * 工具失败重试 1 次后**再 reroute 到 knowledge_retrieve 一次**，检索也失败才降级
      （D3-02）；``retryCount`` 语义不变（首个工具的重试次数，上限 1），
      新增 ``rerouteCount`` / ``totalAttempts`` 承载新行为；
    * ``totalAttempts`` 硬上限 4（每工具首次 + 1 次重试共 2 轮），绝不无限重试。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from app.agent.scoring import (
    DECISION_FALLBACK,
    DECISION_TOOL,
    ROUTE_RETRIEVE,
    IntentScorer,
)
from app.config import Settings, get_logger, get_settings
from app.core.models import (
    AgentResult,
    AgentState,
    ErrorCode,
    ToolCall,
    ToolResult,
)
from app.core.ports import AgentGraph

logger = get_logger(__name__)

#: 单个问题允许的最大工具调用次数（含重试与 reroute），硬上限（D3-02③）
MAX_TOTAL_ATTEMPTS = 4

_TOOL_BY_ROUTE = {
    "retrieve": "knowledge_retrieve",
    "db_query": "db_query",
    "ticket_create": "ticket_create",
}

#: 故障注入别名：``retrieve`` 与 ``knowledge_retrieve`` 等价
_FAULT_ALIASES = {
    "retrieve": "knowledge_retrieve",
    "knowledge_retrieve": "retrieve",
}


class RuleGraphAgent(AgentGraph):
    """零依赖状态机：route(+置信度) -> tool（重试<=1）-> reroute 检索 -> fallback。"""

    def __init__(self, executor: Any = None, settings: Optional[Settings] = None) -> None:
        self._executor = executor
        self._settings = settings or get_settings()
        self._max_retries = max(0, int(self._settings.agent_max_retries))
        self._scorer = IntentScorer(self._settings)

    def set_executor(self, executor: Any) -> None:
        """注入 ToolExecutor（factory 阶段可能尚未创建）。"""
        self._executor = executor

    # ================================================================== 路由
    def route(self, question: str) -> str:
        """关键词规则路由；默认知识检索（**v1 判定语义不变**，D3-03）。"""
        return self._scorer.route(question)

    def route_with_confidence(self, question: str) -> Tuple[str, float, str]:
        """带置信度的路由：低置信强制回落 ``retrieve``（D3-01）。

        Args:
            question: 用户问题。

        Returns:
            ``(final_route, confidence, routing_decision)``；
            ``routing_decision`` ∈ {``tool``, ``fallback_to_retrieve``}。
        """
        return self._scorer.decide(question)

    def score_intent(self, question: str) -> Tuple[str, float]:
        """仅返回 ``(规则路由, 置信度)``，不施加阈值回落（诊断用）。"""
        return self._scorer.score(question)

    def _arguments(self, route: str, state: AgentState) -> Dict[str, Any]:
        """按工具 inputSchema 生成参数。"""
        if route == "db_query":
            arguments: Dict[str, Any] = {"limit": 10}
            for keyword in ("研发部", "人事部", "财务部"):
                if keyword in state.question:
                    arguments["dept"] = keyword
                    break
            else:
                arguments["dept"] = state.question.strip()[:32]
            return arguments
        if route == "ticket_create":
            return {
                "title": state.question[:80],
                "description": state.question,
                "requestId": state.request_id,
                "sessionId": state.session_id,
            }
        return {"query": state.question, "topK": 5}

    def _build_success(self, state: AgentState, result: ToolResult) -> AgentResult:
        """把工具结果转换为 AgentResult（含增量字段）。"""
        route = state.route
        data = result.data
        citations: List[str] = []
        if route == "retrieve" and isinstance(data, list):
            citations = [
                str(item.get("chunkId") or item.get("chunk_id") or "")
                for item in data
                if isinstance(item, dict)
            ]
            citations = [item for item in citations if item]
            answer = (f"已检索到 {len(data)} 条候选段落，请核对原文。" if data
                      else "未检索到段落，请补充文档或更换关键词。")
        elif route == "db_query":
            rows = data if isinstance(data, list) else []
            answer = "数据库查询完成，返回 " + str(len(rows)) + " 条记录：" + json.dumps(
                rows[:3], ensure_ascii=False
            )
        else:
            answer = "工单已创建：" + json.dumps(data, ensure_ascii=False) if data else "工单已提交。"
        return AgentResult(
            route=route,
            answer=answer,
            result=data,
            citation_ids=citations,
            degraded=False,
            retry_count=state.retry_count,
            tool_name=state.tool_call.name if state.tool_call else _TOOL_BY_ROUTE.get(route, ""),
            agent_call_id=state.request_id,
            intent_confidence=state.intent_confidence,
            routing_decision=state.routing_decision,
            reroute_count=state.reroute_count,
            total_attempts=state.total_attempts,
        )

    def _fallback(self, state: AgentState, reason: str = "") -> AgentResult:
        """降级节点：返回确定性响应，degraded=true，绝不无限重试。"""
        logger.warning(
            "agent.fallback",
            extra={
                "requestId": state.request_id,
                "sessionId": state.session_id,
                "route": state.route,
                "toolName": state.tool_call.name if state.tool_call else "",
                "retryCount": state.retry_count,
                "rerouteCount": state.reroute_count,
                "totalAttempts": state.total_attempts,
                "errorCode": ErrorCode.DEP_UNAVAILABLE.value,
                "degraded": True,
                "detail": reason or "tool failed after retry",
            },
        )
        return AgentResult(
            route=state.route or "retrieve",
            answer=(
                "当前工具暂不可用，已切换为降级响应。您的问题："
                + state.question
                + "。建议稍后重试或联系知识库管理员。"
            ),
            result={"fallback": True, "reason": reason},
            citation_ids=[],
            degraded=True,
            retry_count=state.retry_count,
            tool_name=state.tool_call.name if state.tool_call else "",
            agent_call_id=state.request_id,
            error_code=ErrorCode.DEP_UNAVAILABLE.value,
            intent_confidence=state.intent_confidence,
            routing_decision=state.routing_decision,
            reroute_count=state.reroute_count,
            total_attempts=state.total_attempts,
        )

    # ================================================================== 故障注入
    def _should_fail(self, tool_name: str, state: AgentState) -> bool:
        """按 ``state.fault_inject`` 判定本次工具调用是否应注入失败（仅测试用）。"""
        if not self._settings.agent_fault_injection_enabled:
            return False
        injected = set(state.fault_inject or [])
        if not injected:
            return False
        if "all" in injected:
            return True
        expanded = set(injected)
        for name in list(injected):
            alias = _FAULT_ALIASES.get(name)
            if alias:
                expanded.add(alias)
        return tool_name in expanded

    # ================================================================== 执行
    def _run_tool(
        self,
        state: AgentState,
        tool_name: str,
        arguments: Dict[str, Any],
        count_retry: bool,
    ) -> ToolResult:
        """执行单个工具（含首次 + ``AGENT_MAX_RETRIES`` 次重试）。

        Args:
            state: 共享状态（累加 ``total_attempts``，必要时累加 ``retry_count``）。
            tool_name: 工具名。
            arguments: 工具参数。
            count_retry: 是否把重试计入 ``retry_count``（reroute 阶段不计，
                以保持 ``retryCount`` = 首个工具的重试次数这一 v1 语义）。

        Returns:
            最后一次 ``ToolResult``（``ok`` 表示最终是否成功）。
        """
        max_attempts = self._max_retries + 1
        last_result: Optional[ToolResult] = None
        for attempt in range(max_attempts):
            if state.total_attempts >= MAX_TOTAL_ATTEMPTS:
                break
            state.total_attempts += 1
            if self._should_fail(tool_name, state):
                result = ToolResult(
                    ok=False,
                    name=tool_name,
                    error=f"injected fault: {tool_name}",
                    error_code=ErrorCode.DEP_UNAVAILABLE.value,
                )
                logger.warning(
                    "agent.tool.injected_fault",
                    extra={
                        "requestId": state.request_id,
                        "route": state.route,
                        "toolName": tool_name,
                        "faultInject": ",".join(state.fault_inject),
                        "errorCode": ErrorCode.DEP_UNAVAILABLE.value,
                    },
                )
            else:
                try:
                    result = self._executor.call(
                        tool_name,
                        arguments,
                        {"request_id": state.request_id, "session_id": state.session_id},
                    )
                except Exception as exc:  # 兜底：执行器异常按失败处理
                    result = ToolResult(
                        ok=False,
                        name=tool_name,
                        error=str(exc),
                        error_code=ErrorCode.INTERNAL.value,
                    )
            result.retry_count = state.retry_count
            state.tool_result = result
            if result.ok:
                logger.info(
                    "agent.tool.success",
                    extra={
                        "requestId": state.request_id,
                        "route": state.route,
                        "toolName": tool_name,
                        "retryCount": state.retry_count,
                        "rerouteCount": state.reroute_count,
                        "totalAttempts": state.total_attempts,
                        "latencyMs": result.latency_ms,
                    },
                )
                return result
            last_result = result
            if attempt < max_attempts - 1 and state.total_attempts < MAX_TOTAL_ATTEMPTS:
                if count_retry:
                    state.retry_count += 1
                logger.warning(
                    "agent.tool.retry",
                    extra={
                        "requestId": state.request_id,
                        "route": state.route,
                        "toolName": tool_name,
                        "retryCount": state.retry_count,
                        "rerouteCount": state.reroute_count,
                        "totalAttempts": state.total_attempts,
                        "errorCode": result.error_code,
                    },
                )
        return last_result or ToolResult(
            ok=False,
            name=tool_name,
            error="no attempt executed",
            error_code=ErrorCode.DEP_UNAVAILABLE.value,
        )

    def invoke(self, state: AgentState) -> AgentResult:
        """执行状态机：路由 -> 工具（重试<=1）-> reroute 检索 -> 降级。

        失败路径（D3-02 / E13 / E14）：
            1. 首个工具首次失败 → 重试 1 次（``retryCount=1``）；
            2. 仍失败且原路由不是 retrieve → reroute 到 ``knowledge_retrieve``
               （``rerouteCount=1``），该工具同样首次 + 1 次重试；
            3. 检索成功 → ``degraded=false`` + ``citationIds`` 非空；
            4. 检索也失败 → ``_fallback()``（``degraded=true`` +
               ``errorCode=DEP_UNAVAILABLE``）。
            ``totalAttempts`` 全程受 ``MAX_TOTAL_ATTEMPTS=4`` 约束。
        """
        route, confidence, decision = self.route_with_confidence(state.question)
        state.route = route
        state.intent_confidence = confidence
        state.routing_decision = decision
        state.reroute_count = 0
        state.total_attempts = 0
        state.retry_count = 0
        tool_name = _TOOL_BY_ROUTE[route]
        state.tool_call = ToolCall(
            name=tool_name,
            arguments=self._arguments(route, state),
            request_id=state.request_id,
        )
        if self._executor is None:
            return self._fallback(state, reason="tool executor not configured")

        primary = self._run_tool(state, tool_name, state.tool_call.arguments, count_retry=True)
        if primary.ok:
            return self._build_success(state, primary)

        # 已是最优检索路径，无需 reroute（同一工具再试无意义）
        if route == ROUTE_RETRIEVE:
            return self._fallback(state, reason=primary.error or "retrieve failed")

        logger.warning(
            "agent.reroute",
            extra={
                "requestId": state.request_id,
                "sessionId": state.session_id,
                "route": route,
                "toolName": tool_name,
                "retryCount": state.retry_count,
                "rerouteCount": 1,
                "totalAttempts": state.total_attempts,
                "fallback_reason": "tool_failed_reroute_to_retrieve",
                "detail": primary.error or "",
            },
        )
        state.reroute_count = 1
        state.route = ROUTE_RETRIEVE
        state.tool_call = ToolCall(
            name=_TOOL_BY_ROUTE[ROUTE_RETRIEVE],
            arguments=self._arguments(ROUTE_RETRIEVE, state),
            request_id=state.request_id,
        )
        rerouted = self._run_tool(
            state,
            state.tool_call.name,
            state.tool_call.arguments,
            count_retry=False,
        )
        if rerouted.ok:
            return self._build_success(state, rerouted)
        return self._fallback(
            state,
            reason=f"primary={primary.error or 'failed'}; reroute={rerouted.error or 'failed'}",
        )


def compile_state_graph(state_graph_cls: Any, end_marker: Any, rule_agent: RuleGraphAgent) -> Any:
    """用 factory 传入的 langgraph 类型编译状态图。

    本模块不 import langgraph（DESIGN §7.3 核心层零可选库依赖），
    由 factory 在 real 模式下完成惰性导入与 try/except 降级。
    """
    def route_node(current: Dict[str, Any]) -> Dict[str, Any]:
        updated = dict(current)
        updated["route"] = rule_agent.route(str(updated.get("question") or ""))
        return updated

    def tool_node(current: Dict[str, Any]) -> Dict[str, Any]:
        state = AgentState.from_dict(current)
        result = rule_agent.invoke(state)
        updated = dict(current)
        updated.update(result.to_dict())
        return updated

    def fallback_node(current: Dict[str, Any]) -> Dict[str, Any]:
        updated = dict(current)
        updated["degraded"] = True
        updated["answer"] = str(updated.get("answer") or "工具不可用，已降级。")
        return updated

    builder = state_graph_cls(dict)
    builder.add_node("router", route_node)
    builder.add_node("call_tool", tool_node)
    builder.add_node("fallback", fallback_node)
    builder.set_entry_point("router")
    builder.add_conditional_edges(
        "router",
        lambda current: "call_tool" if current.get("route") else "fallback",
        {"call_tool": "call_tool", "fallback": "fallback"},
    )
    builder.add_edge("call_tool", end_marker)
    builder.add_edge("fallback", end_marker)
    return builder.compile()


class LangGraphAgent(AgentGraph):
    """LangGraph StateGraph 实现；状态图由 factory 注入，语义与 RuleGraphAgent 同构。"""

    def __init__(
        self,
        executor: Any = None,
        settings: Optional[Settings] = None,
        compiled_graph: Any = None,
    ) -> None:
        if compiled_graph is None:
            raise RuntimeError("LangGraphAgent 需要 factory 注入已编译的 StateGraph")
        self._rule = RuleGraphAgent(executor=executor, settings=settings)
        self._executor = executor
        self._graph = compiled_graph

    def set_executor(self, executor: Any) -> None:
        """注入 ToolExecutor。"""
        self._executor = executor
        self._rule.set_executor(executor)

    def route(self, question: str) -> str:
        """与 RuleGraphAgent 同构的路由判定。"""
        return self._rule.route(question)

    def route_with_confidence(self, question: str) -> Tuple[str, float, str]:
        """与 RuleGraphAgent 同构的带置信度路由。"""
        return self._rule.route_with_confidence(question)

    def invoke(self, state: AgentState) -> AgentResult:
        """运行已编译的状态图并返回 AgentResult（含增量字段）。"""
        output = self._graph.invoke(state.to_dict())
        return AgentResult(
            route=str(output.get("route") or "retrieve"),
            answer=str(output.get("answer") or ""),
            result=output.get("result"),
            citation_ids=list(output.get("citationIds") or []),
            degraded=bool(output.get("degraded", False)),
            retry_count=int(output.get("retryCount") or 0),
            tool_name=str(output.get("toolName") or ""),
            agent_call_id=str(output.get("agentCallId") or state.request_id),
            error_code=str(output.get("errorCode") or ""),
            intent_confidence=float(output.get("intentConfidence") or 0.0),
            routing_decision=str(output.get("routingDecision") or ""),
            reroute_count=int(output.get("rerouteCount") or 0),
            total_attempts=int(output.get("totalAttempts") or 1),
        )
