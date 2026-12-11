"""I6 鉴权测试：正确/错误凭据、无 Bearer 访问受保护接口、Token 格式校验。"""
from __future__ import annotations

import unittest

import httpx

from tests import harness


class TestAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = harness.new_client(timeout=10.0)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def test_01_correct_credentials_issue_token(self) -> None:
        """正确 appId/secret -> 200 + accessToken/expiresIn。"""
        # Arrange / Act
        response = self.client.post(
            "/api/v1/auth/token",
            json={"appId": harness.APP_ID, "secret": harness.APP_SECRET},
        )
        # Assert
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body.get("code"), "OK", body)
        data = body.get("data") or {}
        token = data.get("accessToken", "")
        self.assertIsInstance(token, str)
        self.assertGreater(len(token), 20)
        self.assertEqual(len(token.split(".")), 3, "Token 应为 appId.expire.signature 三段式")
        self.assertEqual(data.get("expiresIn"), 3600)
        print(f"\n[EVIDENCE][I6-correct] Status=200 token(前32)={token[:32]}... expiresIn=3600")

    def test_02_wrong_secret_returns_401(self) -> None:
        """错误 secret -> 401 UNAUTHORIZED。"""
        response = self.client.post(
            "/api/v1/auth/token",
            json={"appId": harness.APP_ID, "secret": "definitely-wrong-secret"},
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][I6-wrong-secret] Status=401 Body={response.text}")

    def test_03_wrong_appid_returns_401(self) -> None:
        """错误 appId -> 401 UNAUTHORIZED。"""
        response = self.client.post(
            "/api/v1/auth/token",
            json={"appId": "not-exist-app", "secret": harness.APP_SECRET},
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][I6-wrong-appid] Status=401 Body={response.text}")

    def test_04_missing_bearer_protected_endpoint_returns_401(self) -> None:
        """无 Authorization 访问受保护接口 -> 401。"""
        response = self.client.post(
            "/api/v1/retrieve", json={"query": "年假", "topK": 3}
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][I6-no-token] Status=401 Body={response.text}")

    def test_05_malformed_bearer_returns_401(self) -> None:
        """伪造签名/格式错误的 Bearer Token -> 401。"""
        response = self.client.post(
            "/api/v1/retrieve",
            json={"query": "年假", "topK": 3},
            headers={"Authorization": "Bearer demo-app.9999999999999.forged"},
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json().get("code"), "UNAUTHORIZED")
        print(f"[EVIDENCE][I6-forged-token] Status=401 Body={response.text}")

    def test_06_valid_token_accesses_protected_endpoint(self) -> None:
        """合法 Token 可访问受保护接口（200）。"""
        token = harness.issue_token(self.client)
        response = self.client.post(
            "/api/v1/retrieve",
            json={"query": "年假", "topK": 2},
            headers=harness.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json().get("code"), "OK")
        print(f"[EVIDENCE][I6-valid-token] Status=200 Body={response.text[:200]}")

    def test_07_health_endpoints_are_public(self) -> None:
        """I7 健康检查无需 Token。"""
        for path in ("/health", "/actuator/health"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, f"{path} {response.text}")
            self.assertEqual(response.json().get("status"), "UP")
            print(f"[EVIDENCE][I7-public] GET {path} Status=200 Body={response.text[:200]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
