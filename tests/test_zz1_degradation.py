"""故障隔离（P0-02 / I7 / A7）：停止 Python 后网关仍 UP 且问答降级非 500。

本用例会真实停止/重启 Python 进程（故障注入），放在用例序列靠后位置执行，
并在 tearDownClass 中恢复服务、释放端口。
"""
from __future__ import annotations

import time
import unittest

from tests import harness


class TestDegradation(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = harness.new_client(timeout=30.0)
        cls.token = harness.issue_token(cls.client)
        cls.headers = harness.auth_headers(cls.token)
        cls.question = "降级验证用的全新问题-" + str(int(time.time() * 1000)) + "？"
        print(f"\n[SETUP][degradation] 注入前 Python 可达={harness.agent_up()} "
              f"网关可达={harness.gateway_up()} question={cls.question}")

    @classmethod
    def tearDownClass(cls) -> None:
        # 故障注入后必须恢复服务，避免影响后续用例与端口占用
        if not harness.agent_up():
            harness.start_agent()
            # 等待 3s 让健康的 3s 探测缓存过期
            time.sleep(3.2)
        recovered = cls.client.get("/actuator/health")
        print("[TEARDOWN][degradation] Python 已恢复，health Status="
              + str(recovered.status_code) + " Body=" + recovered.text[:200])
        cls.client.close()

    def test_01_stop_python_gateway_health_stays_up_with_reachable_false(self) -> None:
        """停止 Python -> /actuator/health 仍 UP，details.kbAgent.reachable=false。"""
        # Arrange: 故障注入
        harness.stop_agent()
        self.assertFalse(harness.agent_up(), "Python 进程应已停止")
        # 等待健康检查 3 秒 TTL 过期（LocalFallbackService.PROBE_TTL_MS=3000）
        time.sleep(3.4)

        # Act / Assert: Actuator 健康端点
        response = self.client.get("/actuator/health")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body.get("status"), "UP", body)
        # Spring Boot Actuator 原生结构：components.kbAgent.details.reachable
        # 自定义 /health 别名结构：details.kbAgent.reachable（两者都核对）
        components = body.get("components") or {}
        actuator_agent = components.get("kbAgent") or {}
        actuator_details = actuator_agent.get("details") or {}
        alias_agent = (body.get("details") or {}).get("kbAgent") or {}
        reachable_value = actuator_details.get(
            "reachable", alias_agent.get("reachable", "MISSING")
        )
        self.assertNotEqual(reachable_value, "MISSING", body)
        self.assertFalse(reachable_value, f"kbAgent.reachable 应为 false: {body}")
        print(f"[EVIDENCE][degradation-health] GET /actuator/health Status=200 Body={body}")
        print(f"[EVIDENCE][degradation-health-parsed] components.kbAgent.details.reachable="
              f"{actuator_details.get('reachable')} (overall status={body.get('status')})")

        # /health 别名同样语义
        alias = self.client.get("/health")
        self.assertEqual(alias.status_code, 200, alias.text)
        alias_body = alias.json()
        self.assertEqual(alias_body.get("status"), "UP")
        self.assertFalse(
            alias_body.get("details", {}).get("kbAgent", {}).get("reachable"),
            alias_body,
        )
        print(f"[EVIDENCE][degradation-health-alias] GET /health Status=200 Body={alias_body}")

    def test_02_chat_returns_degraded_sse_not_500(self) -> None:
        """Python 不可用时问答返回 SSE + done.degraded=true，且 HTTP 非 500。"""
        status, content_type, events, _, _ = harness.post_sse(
            self.client, "/api/v1/chat/stream",
            {"question": self.question, "sessionId": harness.random_session(), "topK": 5},
            self.headers,
        )
        self.assertNotEqual(status, 500, f"降级不应返回 500: {events}")
        self.assertEqual(status, 200, f"降级应仍返回 SSE 200: {events}")
        self.assertIn("text/event-stream", content_type)

        done_events = harness.events_of(events, "done")
        self.assertEqual(len(done_events), 1, events)
        done = done_events[0]["data"]
        self.assertTrue(done.get("degraded"), f"降级响应 degraded 应为 true: {done}")
        self.assertFalse(done.get("cacheHit"))
        self.assertGreaterEqual(len(harness.events_of(events, "token")), 1)
        self.assertTrue(done.get("answer"), "兜底答案不应为空")
        self.assertIn(self.question[:8], done["answer"], "兜底答案应包含用户问题")
        print(f"[EVIDENCE][degradation-chat] Status=200 CT={content_type} "
              f"token={len(harness.events_of(events,'token'))} done={done}")

    def test_03_resource_endpoints_return_503_not_500(self) -> None:
        """Python 不可用时普通资源接口应 503 DEP_UNAVAILABLE，而非 500。"""
        response = self.client.post(
            "/api/v1/retrieve",
            json={"query": "降级测试", "topK": 3},
            headers=self.headers,
        )
        self.assertNotEqual(response.status_code, 500, response.text)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json().get("code"), "DEP_UNAVAILABLE")
        print(f"[EVIDENCE][degradation-resource] Status=503 Body={response.text}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
