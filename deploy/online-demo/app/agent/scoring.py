"""意图置信度打分（D3-01 / 决策 E：关键词命中强度归一，零依赖、确定性）。

打分公式（DESIGN_INCREMENT §5 T-I04）::

    conf = round(min(0.98, 0.20 + 0.80 * (1 - exp(-sum_weights))), 4)

    * 强信号词权重 0.9，弱/通用词权重 0.3，无命中基线 0.2；
    * **置信度封顶 0.98**：保证 ``INTENT_CONFIDENCE_THRESHOLD=0.99`` 时强信号
      也能被拦下回落检索（D3-01④ 可判定性的前提）；
    * 置信度只统计**被选中路由自身**的关键词集合，避免跨路由关键词相互抬高。

路由判定必须与 v1 ``graph.route()`` **逐字一致**（D3-03 回归保护）：
ticket > retrieve > db > 默认 retrieve。
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence, Tuple

from app.config import Settings, get_settings

# ===== 路由常量 =====
ROUTE_TICKET = "ticket_create"
ROUTE_RETRIEVE = "retrieve"
ROUTE_DB = "db_query"

# ===== 打分常量 =====
STRONG_WEIGHT = 0.9
WEAK_WEIGHT = 0.3
BASE_CONFIDENCE = 0.20
SPAN = 0.80
CONFIDENCE_CAP = 0.98

# ===== 决策标记 =====
DECISION_TOOL = "tool"
DECISION_FALLBACK = "fallback_to_retrieve"

# ===== 关键词表（与 v1 graph.py 完全一致，仅按强度拆分）=====
# 知识类强信号：命中即优先检索，避免"员工年假制度"被误判为 DB 查询
RETRIEVE_STRONG: Tuple[str, ...] = (
    "制度", "政策", "手册", "规定", "流程", "指南", "规范", "章程",
    "年假", "报销", "福利", "入职", "离职", "请假", "考勤", "faq",
)
# 检索类弱/通用词：单独出现不足以判定为知识检索意图
RETRIEVE_WEAK: Tuple[str, ...] = ("是什么", "如何", "怎么办", "说明")

DB_STRONG: Tuple[str, ...] = (
    "数据库", "员工表", "工资", "薪资", "薪酬", "多少人", "多少员工", "员工人数",
    "人数", "有哪些员工", "有哪些同事", "员工名单", "花名册", "sql", "employee", "dept", "salary", "财务数据", "部门人数",
)
DB_WEAK: Tuple[str, ...] = ("报表", "统计")

TICKET_STRONG: Tuple[str, ...] = (
    "工单", "报障", "报修", "故障", "提交工单", "创建工单", "工单创建",
    "ticket", "issue", "缺陷", "bug", "投诉", "申请单",
)
# 工单类关键词均为决定性信号，故不设弱词（避免与强词重复计权）
TICKET_WEAK: Tuple[str, ...] = ()

#: 路由 -> (强词, 弱词)
_ROUTE_KEYWORDS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    ROUTE_TICKET: (TICKET_STRONG, TICKET_WEAK),
    ROUTE_RETRIEVE: (RETRIEVE_STRONG, RETRIEVE_WEAK),
    ROUTE_DB: (DB_STRONG, DB_WEAK),
}

#: 兼容 v1 的整表（ticket 判定用 strong+weak 的并集，保证路由不因拆分而改变）
_ALL_TICKET = TICKET_STRONG + TICKET_WEAK
_ALL_RETRIEVE = RETRIEVE_STRONG + RETRIEVE_WEAK
_ALL_DB = DB_STRONG + DB_WEAK


def _matched(text: str, keywords: Sequence[str]) -> list[str]:
    """返回 ``text`` 中命中的关键词（保持关键词表顺序，去重）。"""
    hits: list[str] = []
    for keyword in keywords:
        if keyword and keyword in text and keyword not in hits:
            hits.append(keyword)
    return hits


class IntentScorer:
    """关键词意图打分器：输出 ``(route, confidence)`` 与回落决策。"""

    def __init__(self, settings: Optional[Settings] = None, threshold: Optional[float] = None) -> None:
        """初始化。

        Args:
            settings: 配置；缺省用全局单例（读取 ``INTENT_CONFIDENCE_THRESHOLD``）。
            threshold: 显式阈值（优先于配置），取值域 [0,1]。
        """
        self._settings = settings or get_settings()
        raw = self._settings.intent_confidence_threshold if threshold is None else threshold
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.55
        self._threshold = min(1.0, max(0.0, value))

    # ------------------------------------------------------------------ 属性
    @property
    def threshold(self) -> float:
        """低置信回落阈值。"""
        return self._threshold

    # ------------------------------------------------------------------ 路由
    @staticmethod
    def route(question: str) -> str:
        """关键词规则路由（与 v1 ``RuleGraphAgent.route`` 逐字等价）。

        Args:
            question: 用户问题。

        Returns:
            ``ticket_create`` / ``retrieve`` / ``db_query`` 之一。
        """
        lowered = (question or "").lower()
        if _matched(lowered, _ALL_TICKET):
            return ROUTE_TICKET
        if _matched(lowered, _ALL_RETRIEVE):
            return ROUTE_RETRIEVE
        if _matched(lowered, _ALL_DB):
            return ROUTE_DB
        return ROUTE_RETRIEVE

    # ------------------------------------------------------------------ 打分
    @staticmethod
    def weights(question: str, route: Optional[str] = None) -> float:
        """返回该问题在指定路由下的关键词权重和。

        Args:
            question: 用户问题。
            route: 目标路由；None 表示先按规则判定路由。

        Returns:
            权重和（无命中为 0.0）。
        """
        lowered = (question or "").lower()
        target = route or IntentScorer.route(lowered)
        strong, weak = _ROUTE_KEYWORDS.get(target, ((), ()))
        total = 0.0
        total += STRONG_WEIGHT * len(_matched(lowered, strong))
        total += WEAK_WEIGHT * len(_matched(lowered, weak))
        return round(total, 4)

    @classmethod
    def confidence_for(cls, question: str, route: Optional[str] = None) -> float:
        """按公式计算置信度（4 位小数，封顶 0.98）。"""
        total = cls.weights(question, route)
        value = BASE_CONFIDENCE + SPAN * (1.0 - math.exp(-total))
        return round(min(CONFIDENCE_CAP, value), 4)

    def score(self, question: str) -> Tuple[str, float]:
        """返回 ``(route, confidence)``；route 为规则判定结果（不做阈值回落）。"""
        route = self.route(question)
        return route, self.confidence_for(question, route)

    def decide(self, question: str) -> Tuple[str, float, str]:
        """返回 ``(final_route, confidence, routing_decision)``。

        置信度低于阈值 → 强制回落 ``retrieve`` 且
        ``routing_decision="fallback_to_retrieve"``（D3-01③）。
        """
        route, confidence = self.score(question)
        if confidence < self._threshold:
            return ROUTE_RETRIEVE, confidence, DECISION_FALLBACK
        return route, confidence, DECISION_TOOL

    # ------------------------------------------------------------------ 诊断
    def describe(self) -> Dict[str, Any]:
        """返回打分器配置快照（供日志/诊断）。"""
        return {
            "threshold": self._threshold,
            "strongWeight": STRONG_WEIGHT,
            "weakWeight": WEAK_WEIGHT,
            "base": BASE_CONFIDENCE,
            "cap": CONFIDENCE_CAP,
        }
