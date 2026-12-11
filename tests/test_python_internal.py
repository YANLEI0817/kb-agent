"""Python /internal/* 端点测试：内网 Token 隔离、memory 模式、MCP 工具清单与热加载。

通过 Python 8001 端口直连验证内部契约（调用方维度：Java 网关 vs Python 内部）。
"""
from __future__ import annotations

import unittest

from tests import harness

INTERNAL_HEADERS = {"X-Internal-Token": harness.INTERNAL_TOKEN}


class TestPythonInternal(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = harness.new_client(base_url=harness.PY, timeout=30.0)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def test_01_internal_health_without_token_returns_401(self) -> None:
        response = self.client.get("/internal/health")
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][internal-no-token] GET /internal/health Status=401 Body={response.text}")

    def test_02_internal_health_with_wrong_token_returns_401(self) -> None:
        response = self.client.get(
            "/internal/health", headers={"X-Internal-Token": "wrong-token"}
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][internal-wrong-token] Status=401 Body={response.text}")

    def test_03_internal_health_reports_memory_mode(self) -> None:
        """memory 降级模式：/internal/health 返回 mode=memory + status=UP。"""
        response = self.client.get("/internal/health", headers=INTERNAL_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        data = body.get("data") or {}
        self.assertEqual(data.get("mode"), "memory", body)
        self.assertEqual(data.get("status"), "UP", body)
        self.assertEqual(body.get("mode"), "memory", "顶层冗余 mode 字段")
        self.assertTrue(data.get("adapters"), "应列出各能力适配器实现")
        self.assertEqual(data["adapters"].get("vector_store"), "MemoryVectorStore", data)
        self.assertEqual(data["adapters"].get("llm"), "MockLLM", data)
        print(f"[EVIDENCE][internal-health] Status=200 mode={data.get('mode')} "
              f"adapters={data.get('adapters')}")

    def test_04_tools_list_contains_four_tools(self) -> None:
        """MCP tools/list 含 4 个工具声明（含声明即接入的 echo_http）。"""
        response = self.client.get("/internal/tools/list", headers=INTERNAL_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        tools = (response.json().get("data") or {}).get("tools") or []
        names = {tool.get("name") for tool in tools}
        expected = {"knowledge_retrieve", "db_query", "ticket_create", "echo_http"}
        self.assertTrue(expected.issubset(names), f"实际工具={names}, 期望包含={expected}")
        self.assertGreaterEqual(len(tools), 4)
        for tool in tools:
            self.assertIn("inputSchema", tool)
            self.assertEqual(tool["inputSchema"].get("type"), "object")
        print(f"[EVIDENCE][MCP-tools-list] Status=200 count={len(tools)} names={sorted(names)}")

    def test_05_tools_reload_returns_200(self) -> None:
        """POST /internal/tools/reload -> 200 + 工具数。"""
        response = self.client.post("/internal/tools/reload", headers=INTERNAL_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json().get("data") or {}
        self.assertGreaterEqual(data.get("count", 0), 4)
        self.assertIn("echo_http", data.get("tools", []))
        print(f"[EVIDENCE][MCP-reload] Status=200 count={data.get('count')} tools={data.get('tools')}")

    def test_06_internal_chat_stream_without_token_returns_401(self) -> None:
        payload = {"question": "年假制度", "sessionId": harness.random_session(), "topK": 3}
        response = self.client.post("/internal/chat/stream", json=payload)
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][internal-chat-no-token] Status=401 Body={response.text}")

    def test_07_internal_chat_stream_with_token(self) -> None:
        """内部 SSE：token* → citation* → result，result.citationIds 非空。"""
        payload = {"question": "年假制度说明", "sessionId": harness.random_session(), "topK": 3}
        status, content_type, events, _, _ = harness.post_sse(
            self.client, "/internal/chat/stream", payload, INTERNAL_HEADERS
        )
        self.assertEqual(status, 200, f"events={events}")
        self.assertIn("text/event-stream", content_type)
        result = harness.event_data(events, "result") or {}
        self.assertTrue(result.get("citationIds"), result)
        self.assertGreaterEqual(len(harness.events_of(events, "token")), 5)
        self.assertFalse(result.get("degraded"), result)
        print(f"[EVIDENCE][internal-chat] Status=200 "
              f"token={len(harness.events_of(events,'token'))} "
              f"citationIds={result.get('citationIds')}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
