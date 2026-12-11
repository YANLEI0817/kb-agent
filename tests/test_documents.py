"""文档入库(I2) / 检索(I3) / 引用跳原文(I4) 的真实 HTTP 集成测试。

通过 Java 网关公网接口驱动，禁止直接调用 Python 内部接口绕过鉴权链路。
"""
from __future__ import annotations

import unittest
from urllib.parse import quote

import httpx

from tests import harness

DOC_TEXT = (
    "企业差旅报销制度：员工出差须提前在系统提交申请，审批通过后方可预订机票与酒店。"
    "住宿费标准为一线城市每晚五百元，其他城市每晚三百元，超标部分需附书面说明。"
    "交通费以经济舱与高铁二等座为标准，票据须在出差结束后三十日内提交财务共享中心。"
    "财务共享中心在收到合规票据后五个工作日内完成审核与打款。"
    "如需延期报销，应在到期前通过邮件向财务经理说明原因并获得书面批准。"
) * 12  # 约 900+ 汉字，确保多分块


class TestDocuments(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = harness.new_client(timeout=20.0)
        cls.token = harness.issue_token(cls.client)
        cls.headers = harness.auth_headers(cls.token)
        cls.doc_id = harness.random_doc_id("doc_qa")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def _ingest(self, doc_id: str, text: str) -> httpx.Response:
        return self.client.post(
            "/api/v1/docs/ingest",
            json={"docId": doc_id, "text": text,
                  "meta": {"title": "QA差旅制度", "source": "qa-docs.txt"}},
            headers=self.headers,
        )

    def test_01_ingest_returns_chunk_count(self) -> None:
        """I2：新 docId 入库 -> 200 + docId + chunkCount>0 + duplicate=false。"""
        response = self._ingest(self.doc_id, DOC_TEXT)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body.get("code"), "OK", body)
        data = body.get("data") or {}
        self.assertEqual(data.get("docId"), self.doc_id)
        self.assertGreater(data.get("chunkCount", 0), 0, "chunkCount 必须 > 0")
        self.assertFalse(data.get("duplicate", True), "首次入库 duplicate 应为 false")
        self.assertTrue(data.get("results"))
        print(
            f"[EVIDENCE][I2-ingest] docId={self.doc_id} Status=200 "
            f"chunkCount={data.get('chunkCount')} duplicate={data.get('duplicate')}"
        )

    def test_02_duplicate_ingest_is_idempotent(self) -> None:
        """I2：同 docId 同内容重复提交 -> duplicate=true，chunkCount 不变。"""
        first = self._ingest(self.doc_id, DOC_TEXT).json()["data"]
        response = self._ingest(self.doc_id, DOC_TEXT)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertTrue(data.get("duplicate"), "重复提交 duplicate 应为 true")
        self.assertEqual(data.get("chunkCount"), first["chunkCount"],
                         "幂等重复提交不应产生新段落")
        print(
            f"[EVIDENCE][I2-idempotent] Status=200 duplicate={data.get('duplicate')} "
            f"chunkCount={data.get('chunkCount')}(首次={first['chunkCount']})"
        )

    def test_03_retrieve_sorted_and_bounded(self) -> None:
        """I3：检索 -> 条数<=topK、score 降序、每段含 chunkId 与文本。"""
        response = self.client.post(
            "/api/v1/retrieve",
            json={"query": "差旅报销住宿费标准", "topK": 3},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        chunks = data.get("chunks") or []
        self.assertGreater(len(chunks), 0, "已入库文档应能检索到段落")
        self.assertLessEqual(len(chunks), 3, "返回条数不得超过 topK")
        self.assertEqual(data.get("count"), len(chunks))
        scores = [float(item.get("score", 0)) for item in chunks]
        self.assertEqual(scores, sorted(scores, reverse=True),
                         f"score 必须降序，实际={scores}")
        for item in chunks:
            self.assertTrue(item.get("chunkId"))
            self.assertTrue(item.get("text"))
            self.assertIn("#c", item["chunkId"], "chunkId 应含 #cNNNN 序号")
        # 打印引用摘要（截断长文本）
        summary = [
            {"chunkId": item["chunkId"], "score": item["score"],
             "textHead": item["text"][:24]}
            for item in chunks
        ]
        print(f"[EVIDENCE][I3-retrieve] Status=200 count={len(chunks)} topK=3 chunks={summary}")

    def test_04_chunk_roundtrip_exact_text(self) -> None:
        """I4：凭 chunkId 取回原文，与检索结果/入库文本逐字一致。"""
        # 自身保证前置数据存在（幂等入库），避免依赖 test_01 的执行顺序
        ingested = self._ingest(self.doc_id, DOC_TEXT)
        self.assertEqual(ingested.status_code, 200, ingested.text)

        retrieve = self.client.post(
            "/api/v1/retrieve",
            json={"query": "票据提交期限财务审核", "topK": 2},
            headers=self.headers,
        )
        self.assertEqual(retrieve.status_code, 200, retrieve.text)
        chunks = retrieve.json()["data"]["chunks"]
        # 向量库是跨用例共享的：只取属于本用例 docId 的段落，避免误取其它文档
        own = [item for item in chunks if item.get("docId") == self.doc_id]
        self.assertTrue(own, f"检索结果中应含本用例文档段落: {[c.get('docId') for c in chunks]}")
        chunk = own[0]
        chunk_id = chunk["chunkId"]
        # chunkId 形如 doc_x#c0001；'#' 在 URL 中是 fragment 分隔符，必须百分号编码
        encoded_chunk_id = quote(chunk_id, safe="")

        response = self.client.get(
            f"/api/v1/docs/{self.doc_id}/chunks/{encoded_chunk_id}", headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data.get("chunkId"), chunk_id)
        self.assertEqual(data.get("docId"), self.doc_id)
        self.assertEqual(data.get("text"), chunk["text"],
                         "I4 取回文本应与检索结果逐字一致")
        self.assertIn(data["text"], DOC_TEXT, "I4 取回文本应是入库原文的子串")
        print(
            f"[EVIDENCE][I4-chunk] GET .../{self.doc_id}/chunks/{chunk_id} Status=200 "
            f"textLen={len(data['text'])} exactMatch={data['text'] == chunk['text']} "
            f"substringOfDoc={data['text'] in DOC_TEXT} textHead={data['text'][:36]}"
        )

    def test_05_invalid_chunk_id_returns_404(self) -> None:
        """I4：不存在 chunkId -> 404 NOT_FOUND。"""
        bad_chunk = self.doc_id + "#c9999"
        response = self.client.get(
            f"/api/v1/docs/{self.doc_id}/chunks/{bad_chunk}", headers=self.headers
        )
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json().get("code"), "NOT_FOUND")
        print(f"[EVIDENCE][I4-not-found] Status=404 Body={response.text}")

    def test_06_retrieve_empty_query_returns_400(self) -> None:
        """I3：空 query -> 400 INVALID_PARAM（不进入下游）。"""
        response = self.client.post(
            "/api/v1/retrieve", json={"query": "", "topK": 3}, headers=self.headers
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I3-empty-query] Status=400 Body={response.text}")

    def test_07_retrieve_topk_clamped(self) -> None:
        """I3：topK 越界 -> 钳制并在 data.clamped 标记。"""
        response = self.client.post(
            "/api/v1/retrieve", json={"query": "差旅制度", "topK": 99}, headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertTrue(data.get("clamped"), "topK=99 应 clamped=true")
        self.assertLessEqual(data.get("count", 99), 20)
        print(
            f"[EVIDENCE][I3-clamped] Status=200 clamped={data.get('clamped')} "
            f"count={data.get('count')} (<=20)"
        )

    def test_08_ingest_empty_text_returns_400(self) -> None:
        """I2：空 text -> 400 INVALID_PARAM。"""
        response = self.client.post(
            "/api/v1/docs/ingest",
            json={"docId": harness.random_doc_id("doc_empty"), "text": ""},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "INVALID_PARAM")
        print(f"[EVIDENCE][I2-empty-text] Status=400 Body={response.text}")

    def test_09_unsupported_file_format_returns_400(self) -> None:
        """I2：非法文件后缀 -> 400 UNSUPPORTED_FORMAT（而非 500）。"""
        response = self.client.post(
            "/api/v1/docs/ingest",
            files={"file": ("malware.exe", b"MZ\x00\x01", "application/octet-stream")},
            data={"docId": harness.random_doc_id("doc_bad")},
            headers=self.headers,
        )
        self.assertNotEqual(response.status_code, 500,
                            f"multipart 入口不应抛 500: {response.text}")
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json().get("code"), "UNSUPPORTED_FORMAT")
        print(f"[EVIDENCE][I2-bad-format] Status=400 Body={response.text}")

    def test_10_valid_txt_file_ingest(self) -> None:
        """I2：合法 TXT 文件上传 -> 200 + chunkCount>0（PRD I2 文件形态）。"""
        doc_id = harness.random_doc_id("doc_file")
        response = self.client.post(
            "/api/v1/docs/ingest",
            files={"file": ("qa_policy.txt", DOC_TEXT.encode("utf-8"))},
            data={"docId": doc_id},
            headers=self.headers,
        )
        self.assertNotEqual(response.status_code, 500,
                            f"合法 TXT 上传不应抛 500: {response.text}")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertGreater(data.get("chunkCount", 0), 0)
        print(f"[EVIDENCE][I2-file-upload] Status=200 docId={doc_id} "
              f"chunkCount={data.get('chunkCount')}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
