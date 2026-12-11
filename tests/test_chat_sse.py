"""I1 SSE 流式问答：事件序列、真流式、缓存短路、输入校验与边界标记。"""
from __future__ import annotations

import unittest

from tests import harness

SEED_TEXT = (
    "企业员工年假制度说明：员工入职满一年享有五天带薪年假，"
    "满十年享有十天，休假需提前三个工作日提交申请并经主管审批。"
    "报销流程规定：差旅费用需在出差结束后三十日内提交发票，"
    "住宿标准按城市分级执行，超标部分需单独说明。"
    "考勤与请假流程由人事部负责解释，异常情况需在系统内登记。"
) * 20  # 约 1800+ 字符，确保切分为多个 chunk


class TestChatSse(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = harness.new_client(timeout=30.0)
        cls.token = harness.issue_token(cls.client)
        cls.headers = harness.auth_headers(cls.token)
        cls.doc_id = harness.random_doc_id("doc_chat")

        response = cls.client.post(
            "/api/v1/docs/ingest",
            json={"docId": cls.doc_id, "text": SEED_TEXT,
                  "meta": {"title": "QA测试制度", "source": "qa-sse.txt"}},
            headers=cls.headers,
        )
        assert response.status_code == 200, f"种子文档入库失败: {response.text}"
        cls.seed_chunks = response.json()["data"]["chunkCount"]
        assert cls.seed_chunks > 0, "种子文档 chunkCount 必须 > 0"
        print(f"\n[SETUP][seed] docId={cls.doc_id} chunkCount={cls.seed_chunks}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def test_01_stream_event_sequence_and_true_streaming(self) -> None:
        """首字/完整事件序列：token>=5、citation>=1、done 非空引用、非降级、非缓存。"""
        # Arrange
        question = "企业年假制度是什么？"  # 新问法，避免命中其它用例的缓存
        payload = {"question": question, "sessionId": harness.random_session(), "topK": 5}

        # Act（流式读取，测量首字延迟）
        status, content_type, events, first_token_at, total = harness.stream_sse(
            self.client, "/api/v1/chat/stream", payload, self.headers
        )

        # Assert
        self.assertEqual(status, 200, f"异常事件: {events}")
        self.assertIn("text/event-stream", content_type)
        names = [event.get("event") for event in events]
        token_events = harness.events_of(events, "token")
        citation_events = harness.events_of(events, "citation")
        done_events = harness.events_of(events, "done")

        self.assertGreaterEqual(len(token_events), 5, f"token 事件数={len(token_events)}")
        self.assertGreaterEqual(len(citation_events), 1, f"citation 事件数={len(citation_events)}")
        self.assertEqual(len(done_events), 1, f"done 必须且仅一次，实际={len(done_events)}")
        self.assertIsNotNone(first_token_at, "未观测到独立 token 事件，疑似一次聚合返回")

        done = done_events[0]["data"]
        self.assertTrue(done.get("citationIds"), "正常作答 citationIds 必须非空")
        self.assertFalse(done.get("degraded"), "正常路径 degraded 应为 false")
        self.assertFalse(done.get("cacheHit"), "首次请求 cacheHit 应为 false")
        self.assertFalse(done.get("truncated"))
        self.assertFalse(done.get("clamped"))
        self.assertTrue(done.get("answer"))

        joined = "".join(event["data"].get("delta", "") for event in token_events)
        self.assertEqual(joined, done["answer"], "token 增量拼接应与 done.answer 一致")
        self.assertLessEqual(first_token_at, 1.2, f"首字延迟 {first_token_at:.3f}s > 1.2s")
        self.assertLessEqual(total, 3.5, f"端到端 {total:.3f}s > 3.5s")

        print(
            f"[EVIDENCE][I1-stream] Status=200 CT={content_type} "
            f"token={len(token_events)} citation={len(citation_events)} done={len(done_events)} "
            f"firstToken={first_token_at:.3f}s total={total:.3f}s "
            f"done={done}"
        )
        print(f"[EVIDENCE][I1-events] 事件顺序(前12)={names[:12]} 总事件数={len(events)}")

    def test_02_second_identical_request_hits_cache(self) -> None:
        """二次相同问题 -> cacheHit=true，且仍按 token/citation/done 序列发出。"""
        question = "报销流程规定的缓存验证问题？"
        payload = {"question": question, "sessionId": harness.random_session(), "topK": 4}

        status1, _, events1, _, _ = harness.post_sse(
            self.client, "/api/v1/chat/stream", payload, self.headers
        )
        done1 = harness.event_data(events1, "done") or {}
        self.assertEqual(status1, 200)
        self.assertFalse(done1.get("cacheHit"), "首次请求应未命中缓存")

        # 换个 sessionId 再次请求：缓存键只由问题归一化+topK 决定
        payload2 = dict(payload)
        payload2["sessionId"] = harness.random_session()
        status2, _, events2, _, _ = harness.post_sse(
            self.client, "/api/v1/chat/stream", payload2, self.headers
        )
        self.assertEqual(status2, 200)
        done2 = harness.event_data(events2, "done") or {}

        self.assertTrue(done2.get("cacheHit"), f"二次请求应命中缓存，done2={done2}")
        self.assertEqual(done1.get("answer"), done2.get("answer"), "缓存命中答案应一致")
        self.assertGreaterEqual(len(harness.events_of(events2, "token")), 1)
        self.assertGreaterEqual(len(harness.events_of(events2, "citation")), 1,
                                "缓存命中也应按 U2 重建 citation 事件")
        self.assertEqual(len(harness.events_of(events2, "done")), 1)
        print(
            f"[EVIDENCE][I1-cache] 1st.cacheHit={done1.get('cacheHit')} "
            f"2nd.cacheHit={done2.get('cacheHit')} tokens2={len(harness.events_of(events2, 'token'))} "
            f"citations2={len(harness.events_of(events2, 'citation'))} answerEqual="
            f"{done1.get('answer') == done2.get('answer')}"
        )

    def test_03_empty_question_returns_400(self) -> None:
        """空 question -> 400 INVALID_PARAM，不进入下游。"""
        response = self.client.post(
            "/api/v1/chat/stream",
            json={"question": "", "sessionId": harness.random_session()},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I1-empty] Status=400 Body={response.text}")

    def test_04_blank_question_returns_400(self) -> None:
        """仅空白 question -> 400 INVALID_PARAM。"""
        response = self.client.post(
            "/api/v1/chat/stream",
            json={"question": "   \t  ", "sessionId": harness.random_session()},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I1-blank] Status=400 Body={response.text}")

    def test_05_invalid_session_id_returns_400(self) -> None:
        """非法 sessionId -> 400 INVALID_PARAM。"""
        response = self.client.post(
            "/api/v1/chat/stream",
            json={"question": "年假制度说明", "sessionId": "bad-session-id"},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I1-bad-session] Status=400 Body={response.text}")

    def test_06_overlong_question_is_truncated(self) -> None:
        """>2000 字符 -> 截断至 2000 且 done.truncated=true。"""
        question = "年假制度说明" * 400 + "？"  # 2400+ 字符
        self.assertGreater(len(question), 2000)
        status, _, events, _, _ = harness.post_sse(
            self.client, "/api/v1/chat/stream",
            {"question": question, "sessionId": harness.random_session(), "topK": 3},
            self.headers,
        )
        self.assertEqual(status, 200)
        done = harness.event_data(events, "done") or {}
        self.assertTrue(done.get("truncated"), f"超长问题应 truncated=true，done={done}")
        self.assertFalse(done.get("clamped"))
        self.assertTrue(done.get("answer"))
        print(
            f"[EVIDENCE][I1-truncated] inputLen={len(question)} Status=200 "
            f"truncated={done.get('truncated')} answerLen={len(done.get('answer', ''))}"
        )

    def test_07_topk_out_of_range_is_clamped(self) -> None:
        """topK 越界 -> 钳制并置 clamped=true。"""
        for top_k in (0, 99):
            status, _, events, _, _ = harness.post_sse(
                self.client, "/api/v1/chat/stream",
                {"question": f"报销制度越界验证{top_k}？", "sessionId": harness.random_session(),
                 "topK": top_k},
                self.headers,
            )
            self.assertEqual(status, 200)
            done = harness.event_data(events, "done") or {}
            self.assertTrue(done.get("clamped"), f"topK={top_k} 应 clamped=true，done={done}")
            print(
                f"[EVIDENCE][I1-clamped] topK={top_k} Status=200 clamped={done.get('clamped')} "
                f"citationCount={len(done.get('citationIds', []))}"
            )

    def test_08_control_chars_rejected(self) -> None:
        """含非法控制字符的 question -> 400。"""
        response = self.client.post(
            "/api/v1/chat/stream",
            json={"question": "年假\x01制度", "sessionId": harness.random_session()},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I1-control-char] Status=400 Body={response.text}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
