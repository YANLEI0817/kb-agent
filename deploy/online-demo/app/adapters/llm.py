"""LLM 适配器：确定性 Mock 逐 token 流式（基线）与 OpenAI-compatible（real，惰性导入）。"""
from __future__ import annotations

from typing import Any, AsyncIterator, Dict, List, Optional

from app.config import get_logger
from app.core.models import Chunk, Token, split_tokens
from app.core.ports import LLM

logger = get_logger(__name__)


class MockLLM(LLM):
    """零依赖确定性生成器：从检索片段组织答案并逐 token yield。"""

    def __init__(self, min_tokens: int = 5) -> None:
        self._min_tokens = max(1, min_tokens)

    def _compose_answer(self, query: str, chunks: List[Chunk]) -> str:
        """基于上下文组织可读答案（确定性，便于测试流式行为）。"""
        if not chunks:
            return "当前知识库未命中相关段落，无法根据现有资料作答。请补充文档，或用更具体的关键词重新提问。"
        lines: List[str] = [
            f"根据知识库检索结果，针对问题「{query}」的回答如下：",
        ]
        for index, chunk in enumerate(chunks[:3], start=1):
            source = chunk.source or chunk.doc_id
            snippet = (chunk.text or "").replace("\n", " ")[:280]
            if len(chunk.text) > 280:
                snippet += "…"
            lines.append(f"[{index}] 来源：{source}；引用ID：{chunk.chunk_id}；内容：{snippet}")
        lines.append("以上为资料摘录，可点击来源核对原文。")
        return "\n".join(lines)

    async def stream_answer(
        self,
        query: str,
        chunks: List[Chunk],
        request_id: str = "",
    ) -> AsyncIterator[Token]:
        """逐 token 异步产出（显式让出事件循环，禁止聚合返回）。"""
        answer = self._compose_answer(query, chunks)
        pieces = split_tokens(answer)
        if len(pieces) < self._min_tokens:
            step = max(1, len(answer) // (self._min_tokens + 1))
            pieces = [answer[i:i + step] for i in range(0, len(answer), step)] or [answer]
        for index, piece in enumerate(pieces):
            yield Token(delta=piece, index=index)

    async def choose_tool(
        self,
        question: str,
        tools: List[Dict[str, Any]],
        request_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Mock 不做 Function Calling；由 RuleGraphAgent 的关键词路由器决策。"""
        return None


class OpenAIChatLLM(LLM):
    """OpenAI-compatible Chat Completions（stream=true + Function Calling）。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout_ms: int = 20000) -> None:
        try:
            from openai import AsyncOpenAI  # noqa: PLC0415 - 惰性导入
        except ImportError as exc:  # pragma: no cover
            logger.warning(
                "openai dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "llm"},
            )
            raise
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "EMPTY",
            timeout=max(1, timeout_ms) / 1000.0,
        )
        self._model = model

    async def stream_answer(
        self,
        query: str,
        chunks: List[Chunk],
        request_id: str = "",
    ) -> AsyncIterator[Token]:
        """流式生成；SSE chunk 到 token 增量 1:1 转发。"""
        context = "\n\n".join(
            f"[{chunk.chunk_id}] (来源 {chunk.source or chunk.doc_id}) {chunk.text}"
            for chunk in chunks[:8]
        )
        system_prompt = (
            "你是企业知识库问答助手。只能基于给定引用段落回答，每个结论必须标注引用 ID；"
            "若上下文不足，明确说明信息不足。不要编造。\n\n可用引用：\n" + context
        )
        stream = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": query},
            ],
            stream=True,
            temperature=0.2,
        )
        index = 0
        try:
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield Token(delta=delta, index=index)
                    index += 1
        finally:
            await stream.close()

    async def choose_tool(
        self,
        question: str,
        tools: List[Dict[str, Any]],
        request_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Function Calling 工具路由。"""
        if not tools:
            return None
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {
                    "role": "system",
                    "content": "你是工具路由器。根据用户问题选择最匹配的工具，必要时填参数。",
                },
                {"role": "user", "content": question},
            ],
            tools=tools,
            tool_choice="auto",
            temperature=0.0,
        )
        if not response.choices:
            return None
        tool_calls = response.choices[0].message.tool_calls or []
        if not tool_calls:
            return None
        return {
            "name": tool_calls[0].function.name,
            "arguments": tool_calls[0].function.arguments,
        }
