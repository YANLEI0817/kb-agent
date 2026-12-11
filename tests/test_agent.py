"""I5 Agent 工具调用：三类意图路由 + degraded/retryCount 字段存在性。"""
from __future__ import annotations

import unittest

from tests import harness

# 关键词与 graph.py 的路由表对齐；避免同时命中多类造成误判
CASES = [
    ("知识检索", "员工年假制度是什么？", "retrieve"),
    ("数据库查询", "统计研发部员工人数", "db_query"),
    ("工单创建", "提交工单报告系统故障", "ticket_create"),
]


class TestAgentInvoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = harness.new_client(timeout=20.0)
        cls.token = harness.issue_token(cls.client)
        cls.headers = harness.auth_headers(cls.token)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def _invoke(self, question: str) -> dict:
        response = self.client.post(
            "/api/v1/agent/invoke",
            json={"question": question, "sessionId": harness.random_session()},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body.get("code"), "OK", body)
        return body.get("data") or {}

    def test_01_route_knowledge_retrieve(self) -> None:
        data = self._invoke("员工年假制度是什么？")
        self.assertEqual(data.get("route"), "retrieve", data)
        self.assertEqual(data.get("toolName"), "knowledge_retrieve", data)
        print(f"[EVIDENCE][I5-route-retrieve] {data}")

    def test_02_route_db_query(self) -> None:
        data = self._invoke("统计研发部员工人数")
        self.assertEqual(data.get("route"), "db_query", data)
        self.assertEqual(data.get("toolName"), "db_query", data)
        print(f"[EVIDENCE][I5-route-db] {data}")

    def test_03_route_ticket_create(self) -> None:
        data = self._invoke("提交工单报告系统故障")
        self.assertEqual(data.get("route"), "ticket_create", data)
        self.assertEqual(data.get("toolName"), "ticket_create", data)
        print(f"[EVIDENCE][I5-route-ticket] {data}")

    def test_04_degraded_and_retry_count_fields_present(self) -> None:
        """每个 I5 响应都必须含 degraded(boolean) 与 retryCount(integer)。"""
        for label, question, expected_route in CASES:
            data = self._invoke(question)
            self.assertIn("degraded", data, f"{label} 缺 degraded 字段: {data}")
            self.assertIn("retryCount", data, f"{label} 缺 retryCount 字段: {data}")
            self.assertIsInstance(data["degraded"], bool, f"{label} degraded 类型错误")
            self.assertIsInstance(data["retryCount"], int, f"{label} retryCount 类型错误")
            self.assertGreaterEqual(data["retryCount"], 0)
            self.assertEqual(data["route"], expected_route, f"{label} 路由错误: {data}")
            self.assertIn("result", data, f"{label} 缺工具结果字段 result")
            print(
                f"[EVIDENCE][I5-fields] {label}: route={data['route']} "
                f"degraded={data['degraded']} retryCount={data['retryCount']} "
                f"toolName={data.get('toolName')}"
            )

    def test_05_empty_question_returns_400(self) -> None:
        response = self.client.post(
            "/api/v1/agent/invoke",
            json={"question": "", "sessionId": harness.random_session()},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I5-empty-question] Status=400 Body={response.text}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
