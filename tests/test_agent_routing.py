"""Agent 决策质量验收（PRD D3-01 / D3-02 / D3-03 / E13 / E14）。

全部通过 Python 内部 ``/internal/agent/invoke`` 真实 HTTP 调用（``intentConfidence``
等为内部契约字段，见 PRD Q9）；网关侧的 v1 路由回归由既有 ``tests/test_agent.py`` 覆盖。

覆盖矩阵：

| 维度 | 用例 |
| --- | --- |
| 置信度 | 强信号 ≥0.55(T01) / 弱信号 <0.55(T02) / 阈值 0.99 全回落(T03) |
| 失败自救 | 单工具注入 -> reroute 成功(T04 工单 / T05 数据库，对称) |
| 降级兜底 | 双失败(T06) / all 注入(T07)，``totalAttempts <= 4`` 恒成立 |
| 路由回归 | 3 类问题 route 与 v1 一致（T01） |
"""
from __future__ import annotations

import unittest
from typing import Any, Dict, List

from tests import harness, iso_agent

#: 独立端口（阈值 0.99 需进程级配置，避免污染共享 8001）
PORT_THRESHOLD_099 = 8025

#: 强信号样本：与 v1 的三类路由一致，用于 D3-03 回归保护
STRONG_CASES = (
    ("知识检索", "员工年假制度是什么？", "retrieve"),
    ("数据库查询", "统计研发部员工人数", "db_query"),
    ("工单创建", "提交工单报告系统故障", "ticket_create"),
)

#: 弱信号样本：无任何强/弱关键词命中 -> 置信度基线 0.20
WEAK_CASES = ("帮我看看这个", "嗯那个东西")

#: 供检索工具命中的固定夹具（幂等；保证 reroute 后 citationIds 非空）
FIXTURE_DOC_ID = "doc_qa_route_fixture"
FIXTURE_TEXT = (
    "员工年假制度：累计工作满一年不满十年的年休假五天，满十年不满二十年的十天，"
    "满二十年的十五天。年假须提前三个工作日通过考勤系统提交申请，由直属主管审批。"
    "工单报障流程：发现系统故障须在工单系统提交工单，注明影响范围与复现步骤，"
    "值班工程师十五分钟内响应，重大故障一小时内给出初步结论。"
    "差旅报销制度：住宿费一线城市每晚五百元，票据须在出差结束后三十日内提交财务共享中心。"
)


class TestAgentRouting(unittest.TestCase):
    """D3 意图置信度 / 低置信回落 / reroute 自救 / 降级兜底。"""

    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = iso_agent.internal_client(harness.PY, timeout=120.0)
        # 自备夹具：不依赖其它用例的执行顺序（保证 reroute 后必有引用）
        response = iso_agent.ingest_text(cls.client, FIXTURE_DOC_ID, FIXTURE_TEXT, "路由夹具")
        assert response.status_code == 200, response.text

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    # ------------------------------------------------------------------ T01 强信号
    def test_01_strong_signals_confidence_and_route(self) -> None:
        """D3-01②/D3-03：强信号 ``conf >= 0.55``、``routingDecision == tool`` 且 route 与 v1 一致。"""
        rows: List[str] = []
        for label, question, expected_route in STRONG_CASES:
            data = iso_agent.invoke(self.client, question)
            confidence = float(data.get("intentConfidence") or 0.0)
            self.assertGreaterEqual(confidence, 0.55,
                                    f"{label} 置信度应 >=0.55: {iso_agent.dump(data)}")
            self.assertLessEqual(confidence, 1.0, f"{label} 置信度应在 [0,1]: {confidence}")
            self.assertEqual(data.get("route"), expected_route,
                             f"{label} route 与 v1 不一致: {iso_agent.dump(data)}")
            self.assertEqual(data.get("routingDecision"), "tool", data)
            self.assertFalse(data.get("degraded"), data)
            self.assertIsInstance(data.get("rerouteCount"), int, data)
            self.assertIsInstance(data.get("totalAttempts"), int, data)
            rows.append(f"{label}: route={data['route']} conf={confidence} "
                        f"decision={data.get('routingDecision')} "
                        f"retryCount={data.get('retryCount')} "
                        f"totalAttempts={data.get('totalAttempts')}")
        print("[EVIDENCE][D3-01②/D3-03] " + " ｜ ".join(rows))

    # ------------------------------------------------------------------ T02 弱信号
    def test_02_weak_signals_fall_back_to_retrieve(self) -> None:
        """D3-01③：弱信号 ``conf < 0.55``、``route=retrieve``、``routingDecision=fallback_to_retrieve``。"""
        rows: List[str] = []
        for question in WEAK_CASES:
            data = iso_agent.invoke(self.client, question)
            confidence = float(data.get("intentConfidence") or 0.0)
            self.assertLess(confidence, 0.55,
                            f"弱信号置信度应 <0.55: {iso_agent.dump(data)}")
            self.assertEqual(data.get("route"), "retrieve", data)
            self.assertEqual(data.get("routingDecision"), "fallback_to_retrieve", data)
            self.assertEqual(data.get("toolName"), "knowledge_retrieve", data)
            self.assertFalse(data.get("degraded"),
                             f"低置信回落检索应成功而非降级: {iso_agent.dump(data)}")
            rows.append(f"{question}: conf={confidence} route={data['route']} "
                        f"decision={data.get('routingDecision')} "
                        f"citationCount={len(data.get('citationIds') or [])}")
        print("[EVIDENCE][D3-01③] " + " ｜ ".join(rows))

    # ------------------------------------------------------------------ T03 阈值生效
    def test_03_threshold_099_falls_back_all_strong(self) -> None:
        """D3-01④：``INTENT_CONFIDENCE_THRESHOLD=0.99`` -> 三类强信号全部回落 retrieve。"""
        with iso_agent.IsolatedAgent(
            PORT_THRESHOLD_099,
            env={"INTENT_CONFIDENCE_THRESHOLD": "0.99"},
            name="threshold099",
        ) as agent:
            client = agent.client()
            try:
                rows: List[str] = []
                for label, question, v1_route in STRONG_CASES:
                    data = iso_agent.invoke(client, question)
                    confidence = float(data.get("intentConfidence") or 0.0)
                    self.assertLess(confidence, 0.99,
                                    f"{label} 置信度应被阈值 0.99 拦下: {iso_agent.dump(data)}")
                    self.assertEqual(data.get("route"), "retrieve",
                                     f"{label} 阈值 0.99 时应回落 retrieve（v1 为 {v1_route}）: "
                                     f"{iso_agent.dump(data)}")
                    self.assertEqual(data.get("routingDecision"), "fallback_to_retrieve", data)
                    rows.append(f"{label}(v1={v1_route}): conf={confidence} -> "
                                f"route={data['route']} decision={data.get('routingDecision')}")
                print("[EVIDENCE][D3-01④] " + " ｜ ".join(rows))
            finally:
                client.close()

    # ------------------------------------------------------------------ T04 工单 reroute
    def test_04_ticket_fault_reroutes_to_retrieve(self) -> None:
        """D3-02①/E13：仅注入工单工具失败 -> reroute 检索成功，``degraded=false`` + 引用非空。"""
        data = iso_agent.invoke(self.client, "提交工单报告系统故障", fault_inject=["ticket_create"])
        self.assertEqual(data.get("route"), "retrieve", data)
        self.assertEqual(data.get("toolName"), "knowledge_retrieve", data)
        self.assertFalse(data.get("degraded"), f"reroute 成功不得标记降级: {iso_agent.dump(data)}")
        self.assertTrue(data.get("citationIds"),
                        f"reroute 成功后 citationIds 必须非空: {iso_agent.dump(data)}")
        self.assertEqual(int(data.get("retryCount") or 0), 1, data)
        self.assertEqual(int(data.get("rerouteCount") or 0), 1, data)
        self.assertLessEqual(int(data.get("totalAttempts") or 0), 4, data)
        print(f"[EVIDENCE][D3-02①/E13] 注入 ticket_create -> route={data['route']} "
              f"toolName={data.get('toolName')} degraded={data.get('degraded')} "
              f"retryCount={data.get('retryCount')} rerouteCount={data.get('rerouteCount')} "
              f"totalAttempts={data.get('totalAttempts')} "
              f"citationIds={data.get('citationIds')}")

    # ------------------------------------------------------------------ T05 数据库 reroute（对称）
    def test_05_db_fault_reroutes_to_retrieve(self) -> None:
        """D3-02 对称验证：注入 db_query 失败同样 reroute 检索成功（任意工具一致）。"""
        data = iso_agent.invoke(self.client, "统计研发部员工人数", fault_inject=["db_query"])
        self.assertEqual(data.get("route"), "retrieve", data)
        self.assertFalse(data.get("degraded"), iso_agent.dump(data))
        self.assertTrue(data.get("citationIds"), iso_agent.dump(data))
        self.assertEqual(int(data.get("retryCount") or 0), 1, data)
        self.assertEqual(int(data.get("rerouteCount") or 0), 1, data)
        self.assertLessEqual(int(data.get("totalAttempts") or 0), 4, data)
        print(f"[EVIDENCE][D3-02-symmetry] 注入 db_query -> route={data['route']} "
              f"degraded={data.get('degraded')} rerouteCount={data.get('rerouteCount')} "
              f"totalAttempts={data.get('totalAttempts')} "
              f"citationIds={data.get('citationIds')}")

    # ------------------------------------------------------------------ T06 双失败
    def test_06_double_fault_degrades_with_bounded_attempts(self) -> None:
        """D3-02②/E14：工具 + 检索均失败 -> ``degraded=true`` / ``DEP_UNAVAILABLE`` / 尝试 <=4。"""
        data = iso_agent.invoke(
            self.client, "提交工单报告系统故障",
            fault_inject=["ticket_create", "knowledge_retrieve"],
        )
        self.assertTrue(data.get("degraded"), f"双失败必须降级: {iso_agent.dump(data)}")
        self.assertEqual(data.get("errorCode"), "DEP_UNAVAILABLE", data)
        self.assertEqual(data.get("route"), "retrieve", data)
        self.assertFalse(data.get("citationIds"), "降级响应不应带引用")
        self.assertEqual(int(data.get("retryCount") or 0), 1, data)
        self.assertEqual(int(data.get("rerouteCount") or 0), 1, data)
        attempts = int(data.get("totalAttempts") or 0)
        self.assertLessEqual(attempts, 4, f"totalAttempts 必须 <=4，实际 {attempts}")
        self.assertGreaterEqual(attempts, 1, data)
        print(f"[EVIDENCE][D3-02②/E14] 双失败 -> degraded={data.get('degraded')} "
              f"errorCode={data.get('errorCode')} retryCount={data.get('retryCount')} "
              f"rerouteCount={data.get('rerouteCount')} totalAttempts={attempts}")

    # ------------------------------------------------------------------ T07 all 注入
    def test_07_all_fault_never_retries_infinitely(self) -> None:
        """D3-02③：``faultInject=["all"]`` 下仍不得无限重试（``totalAttempts <= 4``）。"""
        for question in ("提交工单报告系统故障", "员工年假制度是什么？"):
            data = iso_agent.invoke(self.client, question, fault_inject=["all"])
            attempts = int(data.get("totalAttempts") or 0)
            self.assertLessEqual(attempts, 4,
                                 f"totalAttempts 必须 <=4，实际 {attempts}: {iso_agent.dump(data)}")
            self.assertTrue(data.get("degraded"), iso_agent.dump(data))
            self.assertEqual(data.get("errorCode"), "DEP_UNAVAILABLE", data)
            print(f"[EVIDENCE][D3-02③] question={question} degraded={data.get('degraded')} "
                  f"errorCode={data.get('errorCode')} retryCount={data.get('retryCount')} "
                  f"rerouteCount={data.get('rerouteCount')} totalAttempts={attempts}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
