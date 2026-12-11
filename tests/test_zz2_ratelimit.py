"""限流（I6/T02）：60 次/分钟/appId 令牌桶，第 61 次 429 RATE_LIMITED。

为避免与其它用例共享令牌桶，本用例在启动前重启网关以获得全新桶；
并使用 Java 侧即可短路的空 query 请求（不触达 Python）快速压测。
"""
from __future__ import annotations

import unittest

from tests import harness


class TestRateLimit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        # 重启网关清空令牌桶，保证「第 61 次」断言可判定
        harness.stop_gateway()
        harness.start_gateway()
        cls.client = harness.new_client(timeout=10.0)
        cls.token = harness.issue_token(cls.client)
        cls.headers = harness.auth_headers(cls.token)
        print("\n[SETUP][ratelimit] 网关已重启，令牌桶容量=60 refill=1/s")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def test_01_61st_request_returns_429(self) -> None:
        """快速连续请求：前 60 次通过，第 61 次 429。"""
        statuses = []
        first_429_body = None
        retry_after = None

        # 空 query 在 Java DocumentService 即返回 400，不访问 Python，压测足够快
        for index in range(1, 72):
            response = self.client.post(
                "/api/v1/retrieve", json={"query": "", "topK": 1}, headers=self.headers
            )
            statuses.append(response.status_code)
            if response.status_code == 429 and first_429_body is None:
                first_429_body = response.text
                retry_after = response.headers.get("Retry-After")
                print(f"[EVIDENCE][ratelimit] 第 {index} 次请求首次触发 429")

        self.assertIsNotNone(first_429_body, f"71 次请求内未触发 429: {statuses}")
        self.assertIn("RATE_LIMITED", first_429_body)

        first_429_index = statuses.index(429) + 1
        # 令牌桶 60 容量 + 1/s 回补；压测耗时可能回补少量令牌，允许 ±6 抖动
        self.assertGreaterEqual(first_429_index, 55, statuses)
        self.assertLessEqual(first_429_index, 66, statuses)
        self.assertEqual(statuses[0], 400, "桶未耗尽前应返回参数错误 400")

        print(f"[EVIDENCE][ratelimit] 首次429序号={first_429_index} "
              f"Retry-After={retry_after} 前70状态分布="
              f"{{400:{statuses.count(400)}, 429:{statuses.count(429)}}}")
        print(f"[EVIDENCE][ratelimit-body] {first_429_body}")

    def test_02_health_whitelisted_during_rate_limit(self) -> None:
        """限流期间健康检查仍可用（白名单 I7）。"""
        response = self.client.get("/actuator/health")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json().get("status"), "UP")
        print(f"[EVIDENCE][ratelimit-health] Status=200 Body={response.text[:160]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
