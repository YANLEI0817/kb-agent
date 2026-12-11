"""解析层增强验收（PRD D1-01..D1-06 / E1 / E3 / E4 / E5）。

全部结论通过**真实 HTTP 入口**获得（Python 内部 ``/internal/*`` 与 Java 网关
``/api/v1/*`` 两个调用方维度），不直接调用 ``Parser`` 内部函数。

覆盖矩阵（对称 / 数据形态 / 分支）：

| 维度 | 用例 |
| --- | --- |
| 引擎选择 | pdfplumber 优先(T01) / pdfplumber 缺失回退 pypdf(T06) / 双缺 400(T07) |
| 数据形态 | 多页(3 页页码保真 T02) / 表格(T03) / 超大(120 页分批 T04) / 超长多段落(T05) / 无文字层(T08) / 损坏(T10) |
| 分支 | 成功 / 降级(OCR 缺失) / 拒绝(400 双缺、400 损坏) |
| 调用方 | Python 内部(T01-T05,T08,T10) + Java 网关(T09) |
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from tests import harness, iso_agent

#: 中文 CID 字体（reportlab 内置 STSong-Light，无需外部字体文件）
CJK_FONT = "STSong-Light"
PAGE_MARKERS = ("PAGE1MARKER", "PAGE2MARKER", "PAGE3MARKER")
TABLE_HEADER = ("城市", "住宿标准", "报销上限")
TABLE_ROWS = (("北京", "六百元每晚", "三千元"), ("上海", "五百元每晚", "两千五百元"))
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64

#: 独立端口（与 harness 的 8001/8080 隔离）
PORT_PYPDF_ONLY = 8021
PORT_NO_ENGINE = 8022


# ---------------------------------------------------------------------------
# PDF 构造（reportlab）
# ---------------------------------------------------------------------------
def _register_font() -> str:
    """注册中文 CID 字体（幂等），返回字体名。"""
    try:
        pdfmetrics.getFont(CJK_FONT)
    except Exception:
        pdfmetrics.registerFont(UnicodeCIDFont(CJK_FONT))
    return CJK_FONT


def build_marker_pdf(path: Path) -> None:
    """3 页 PDF：第 n 页含唯一 ASCII 标记 ``PAGEnMARKER``（页码保真用）。

    注意：正文用 ASCII —— reportlab 的 CID 子集在多页 canvas 下仅首页保留
    中文字形映射（实测第 2 页起中文被抽成占位符），标记用 ASCII 才能稳定断言。
    """
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setFont(CJK_FONT, 16)
    for page_no in (1, 2, 3):
        pdf.drawString(60, 760, f"PAGE{page_no}MARKER")
        pdf.drawString(60, 730, f"body text of page {page_no} for page fidelity check")
        pdf.showPage()
    pdf.save()


def build_table_pdf(path: Path) -> None:
    """2 数据行 × 3 列表格 PDF（带网格线，供 pdfplumber.extract_tables 识别）。"""
    font = _register_font()
    style = ParagraphStyle("cn", fontName=font, fontSize=11, leading=17)
    document = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=50, rightMargin=50, topMargin=50, bottomMargin=50,
    )
    story: List[Any] = [Paragraph("表一 差旅住宿标准表", style), Spacer(1, 12)]
    data = [list(TABLE_HEADER)] + [list(row) for row in TABLE_ROWS]
    table = Table(data, colWidths=[110, 140, 160])
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.8, colors.black),
                ("FONTNAME", (0, 0), (-1, -1), font),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(table)
    document.build(story)


def build_many_pages_pdf(path: Path, pages: int = 120) -> None:
    """``pages`` 页 PDF（每页一行 ASCII 文本），用于验证 ``BATCH_PAGES=50`` 分批。"""
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setFont(CJK_FONT, 12)
    for index in range(1, pages + 1):
        pdf.drawString(60, 760, f"Page {index} manual body number {index:03d}")
        pdf.showPage()
    pdf.save()


def build_scanned_pdf(path: Path) -> None:
    """扫描型 PDF：第 1 页有文字层，第 2 页只有矢量图形（无文字层）。"""
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setFont(CJK_FONT, 14)
    pdf.drawString(60, 760, "扫描件封面页：本页有文字层")
    pdf.showPage()
    pdf.rect(60, 400, 300, 200, stroke=1, fill=0)
    pdf.showPage()
    pdf.save()


def build_ascii_pdf(path: Path) -> None:
    """单页纯 ASCII PDF（Helvetica），确保 pypdf 回退引擎也能抽取到文本。"""
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setFont("Helvetica", 14)
    pdf.drawString(60, 760, "Hello Page One ASCII only for pypdf fallback")
    pdf.showPage()
    pdf.save()


# ---------------------------------------------------------------------------
# 期望值计算（按 PRD/DESIGN 的分块算法独立复算，不读实现内部状态）
# ---------------------------------------------------------------------------
def expected_chunk_count(paragraphs: Sequence[str],
                         size: int = CHUNK_SIZE,
                         overlap: int = CHUNK_OVERLAP) -> int:
    """按「512 字符窗口 / 64 字符重叠」算法复算 chunk 总数。"""
    step = size - min(overlap, size - 1)
    total = 0
    for text in paragraphs:
        start = 0
        while start < len(text):
            end = min(start + size, len(text))
            total += 1
            if end >= len(text):
                break
            start += step
    return total


def build_long_paragraphs() -> List[str]:
    """构造 3 个 > 1000 字符的段落（段落内无空行，段间用两个换行分隔）。

    每条句子带唯一序号，保证不同滑窗切出的 chunk 文本互不相同 —— 否则纯重复
    文本会让"文本互不相同"这条断言失去意义。
    """
    paragraphs: List[str] = []
    for index in (1, 2, 3):
        body = "".join(
            f"第{index}段第{seq:02d}条 知识库入库文档须经内容审核与格式校验，"
            f"引用片段须可回溯原文页码与段落。"
            for seq in range(1, 21)
        )
        paragraphs.append(f"第{index}段。" + body)
    return paragraphs


class TestParserEnhance(unittest.TestCase):
    """D1 解析层增强：引擎链 / 页码 / 表格 / 分批 / chunkId 唯一 / OCR 降级。"""

    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        _register_font()
        cls.workdir = Path(tempfile.mkdtemp(prefix="qa_parser_pdf_"))
        cls.pdf_marker = cls.workdir / "marker3.pdf"
        cls.pdf_table = cls.workdir / "table2x3.pdf"
        cls.pdf_many = cls.workdir / "manual120.pdf"
        cls.pdf_scan = cls.workdir / "scanned.pdf"
        cls.pdf_ascii = cls.workdir / "ascii1.pdf"
        build_marker_pdf(cls.pdf_marker)
        build_table_pdf(cls.pdf_table)
        build_many_pages_pdf(cls.pdf_many, 120)
        build_scanned_pdf(cls.pdf_scan)
        build_ascii_pdf(cls.pdf_ascii)
        cls.client = iso_agent.internal_client(harness.PY, timeout=180.0)
        cls.gateway_client = harness.new_client(timeout=60.0)
        cls.gateway_headers = harness.auth_headers(harness.issue_token(cls.gateway_client))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()
        cls.gateway_client.close()

    # ------------------------------------------------------------------ 内部工具
    def _ingest_pdf(self, pdf_path: Path, doc_id: str) -> Tuple[int, Dict[str, Any], str]:
        """内部 API 上传 PDF，返回 ``(status, data, raw_text)``。"""
        response = self.client.post(
            "/internal/ingest",
            files={"file": (pdf_path.name, pdf_path.read_bytes(), "application/pdf")},
            data={"docId": doc_id, "title": pdf_path.stem, "source": pdf_path.name},
        )
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        return response.status_code, (body.get("data") or {}), response.text

    def _all_chunks(self, doc_id: str, count: int) -> List[Dict[str, Any]]:
        return iso_agent.all_chunks(self.client, doc_id, count)

    # ------------------------------------------------------------------ T01 引擎优先
    def test_01_pdfplumber_preferred_engine(self) -> None:
        """D1-01①：装 pdfplumber 时 PDF 入库 200 且 ``parserInfo.engine == pdfplumber``。"""
        doc_id = harness.random_doc_id("doc_eng")
        status, data, raw = self._ingest_pdf(self.pdf_marker, doc_id)
        self.assertEqual(status, 200, raw)
        info = data.get("parserInfo") or {}
        self.assertEqual(info.get("format"), "pdf", info)
        self.assertEqual(info.get("engine"), "pdfplumber", info)
        self.assertEqual(info.get("pagesProcessed"), 3, info)
        self.assertEqual(info.get("batches"), 1, info)
        self.assertEqual(info.get("partial"), False, info)
        print(f"[EVIDENCE][D1-01①] Status=200 docId={doc_id} chunkCount={data.get('chunkCount')} "
              f"parserInfo={iso_agent.dump(info)}")

    # ------------------------------------------------------------------ T02 页码保真
    def test_02_page_number_fidelity(self) -> None:
        """D1-02：3 页 PDF 的第 n 页标记所在 chunk，其 ``locator.page == n``（3/3）。"""
        doc_id = harness.random_doc_id("doc_page")
        status, data, raw = self._ingest_pdf(self.pdf_marker, doc_id)
        self.assertEqual(status, 200, raw)
        count = int(data.get("chunkCount") or 0)
        self.assertGreaterEqual(count, 3, data)
        chunks = self._all_chunks(doc_id, count)

        marker_pages: Dict[str, int] = {}
        for chunk in chunks:
            text = str(chunk.get("text") or "")
            page = int((chunk.get("locator") or {}).get("page") or 0)
            for marker in PAGE_MARKERS:
                if marker in text:
                    marker_pages[marker] = page
        for index, marker in enumerate(PAGE_MARKERS, start=1):
            self.assertIn(marker, marker_pages, f"未找到 {marker} 所在 chunk: {chunks}")
            self.assertEqual(marker_pages[marker], index,
                             f"{marker} 的 locator.page 应为 {index}，实际 {marker_pages[marker]}")
        print(f"[EVIDENCE][D1-02] docId={doc_id} chunkCount={count} "
              f"markerPages={marker_pages} (3/3 正确)")

    # ------------------------------------------------------------------ T03 表格行列
    def test_03_table_row_blocks_locator(self) -> None:
        """D1-04①：2×3 表格按行成块，locator 带 page/table/row/col，且可被检索命中。"""
        doc_id = harness.random_doc_id("doc_tbl")
        status, data, raw = self._ingest_pdf(self.pdf_table, doc_id)
        self.assertEqual(status, 200, raw)
        info = data.get("parserInfo") or {}
        self.assertGreaterEqual(int(info.get("tableCount") or 0), 1, info)
        self.assertTrue(info.get("tableAligned"), info)

        count = int(data.get("chunkCount") or 0)
        chunks = self._all_chunks(doc_id, count)
        row_blocks = [
            chunk for chunk in chunks
            if (chunk.get("locator") or {}).get("table") is not None
        ]
        self.assertTrue(row_blocks, f"未找到表格行块: {[c.get('locator') for c in chunks]}")

        rows: Dict[int, Dict[str, Any]] = {}
        for chunk in row_blocks:
            locator = chunk.get("locator") or {}
            self.assertEqual(int(locator.get("page") or 0), 1, locator)
            self.assertEqual(int(locator.get("table") or 0), 1, locator)
            self.assertEqual(int(locator.get("col") or 0), len(TABLE_HEADER), locator)
            rows[int(locator.get("row") or 0)] = chunk

        self.assertEqual(sorted(rows), [1, 2], f"应有 2 个数据行块，实际 row={sorted(rows)}")
        for row_index, expected in zip((1, 2), TABLE_ROWS):
            text = str(rows[row_index].get("text") or "")
            for header in TABLE_HEADER:
                self.assertIn(header, text, f"行块应含表头 {header}: {text!r}")
            for cell in expected:
                self.assertIn(cell, text, f"行块应含单元格 {cell}: {text!r}")

        hits = iso_agent.retrieve(self.client, "城市 住宿标准 北京 六百元每晚", top_k=5)
        table_hits = [hit for hit in hits if (hit.get("locator") or {}).get("table") is not None]
        self.assertTrue(table_hits, f"表格内容应可被检索命中，实际 hits={[h.get('chunkId') for h in hits]}")
        print(f"[EVIDENCE][D1-04①] docId={doc_id} tableCount={info.get('tableCount')} "
              f"tableAligned={info.get('tableAligned')} rowBlocks="
              f"{ {r: rows[r]['chunkId'] for r in sorted(rows)} } "
              f"hitTableChunks={[h['chunkId'] for h in table_hits]}")

    # ------------------------------------------------------------------ T04 分批
    def test_04_batches_for_120_pages(self) -> None:
        """D1-05①：120 页 PDF -> ``batches==3``、``pagesProcessed==120``、单批 <=50。"""
        doc_id = harness.random_doc_id("doc_big")
        status, data, raw = self._ingest_pdf(self.pdf_many, doc_id)
        self.assertEqual(status, 200, raw)
        info = data.get("parserInfo") or {}
        self.assertEqual(int(info.get("pageCount") or 0), 120, info)
        self.assertEqual(int(info.get("batches") or 0), 3, info)
        self.assertEqual(int(info.get("pagesProcessed") or 0), 120, info)
        self.assertEqual(int(info.get("batchSize") or 0), 50, info)
        self.assertLessEqual(int(info.get("batchSize") or 0), 50, "单批页数必须 <= 50")
        self.assertEqual(int(info.get("failedBatches") or 0), 0, info)
        self.assertFalse(info.get("partial"), info)
        self.assertGreater(int(data.get("chunkCount") or 0), 0, data)
        print(f"[EVIDENCE][D1-05①] Status=200 docId={doc_id} chunkCount={data.get('chunkCount')} "
              f"batches={info.get('batches')} pagesProcessed={info.get('pagesProcessed')} "
              f"batchSize={info.get('batchSize')}")

    # ------------------------------------------------------------------ T05 chunkId 唯一
    def test_05_chunk_id_unique_across_paragraphs(self) -> None:
        """D1-06：3 段落 × >512 字 -> chunkCount==N 且 chunkId 去重数==N、文本互不相同。"""
        paragraphs = build_long_paragraphs()
        full_text = "\n\n".join(paragraphs)
        expected = expected_chunk_count(paragraphs)
        self.assertGreaterEqual(expected, 6, "构造文本应至少产生 6 个 chunk")

        doc_id = harness.random_doc_id("doc_uniq")
        response = self.client.post(
            "/internal/ingest",
            json={"docId": doc_id, "text": full_text, "meta": {"title": "唯一性样本"}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json().get("data") or {}
        count = int(data.get("chunkCount") or 0)
        self.assertEqual(count, expected, f"chunkCount 应为 {expected}，实际 {count}")

        chunks = self._all_chunks(doc_id, count)
        chunk_ids = [str(chunk.get("chunkId") or "") for chunk in chunks]
        texts = [str(chunk.get("text") or "") for chunk in chunks]
        self.assertEqual(len(set(chunk_ids)), count,
                         f"chunkId 必须全局唯一（去重数={len(set(chunk_ids))}, 总数={count}）")
        self.assertEqual(len(set(texts)), count, "各 chunk 文本必须互不相同")
        for chunk, text in zip(chunks, texts):
            self.assertIn(text, full_text, f"chunk 文本必须是原文子串: {chunk.get('chunkId')}")
        print(f"[EVIDENCE][D1-06] docId={doc_id} chunkCount={count} uniqueIds={len(set(chunk_ids))} "
              f"uniqueTexts={len(set(texts))} expected={expected}")

    # ------------------------------------------------------------------ T06 pypdf 回退
    def test_06_fallback_to_pypdf_when_pdfplumber_missing(self) -> None:
        """D1-01②/E3：屏蔽 pdfplumber -> 200 且 ``engine == pypdf``（同文件对照 pdfplumber）。"""
        content = self.pdf_ascii.read_bytes()

        # 对照：共享 8001 进程（pdfplumber 可用）
        doc_main = harness.random_doc_id("doc_eng_main")
        main_status, main_data, main_raw = self._ingest_pdf(self.pdf_ascii, doc_main)
        self.assertEqual(main_status, 200, main_raw)
        main_engine = (main_data.get("parserInfo") or {}).get("engine")
        self.assertEqual(main_engine, "pdfplumber", main_data)

        with iso_agent.IsolatedAgent(
            PORT_PYPDF_ONLY, block_modules=["pdfplumber"], name="pypdf_only"
        ) as agent:
            client = agent.client()
            try:
                doc_id = harness.random_doc_id("doc_eng_pypdf")
                response = iso_agent.ingest_file(client, "ascii1.pdf", content, doc_id)
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json().get("data") or {}
                info = data.get("parserInfo") or {}
                self.assertEqual(info.get("engine"), "pypdf", info)
                self.assertGreater(int(data.get("chunkCount") or 0), 0, data)
                print(f"[EVIDENCE][D1-01②/E3] pdfplumber 可用 engine={main_engine} ｜ "
                      f"屏蔽后 Status=200 engine={info.get('engine')} "
                      f"chunkCount={data.get('chunkCount')} parserInfo={iso_agent.dump(info)}")
            finally:
                client.close()

    # ------------------------------------------------------------------ T07 双引擎皆缺
    def test_07_both_engines_missing_returns_400(self) -> None:
        """D1-01③/E4：双引擎皆缺 -> **400 UNSUPPORTED_FORMAT**（精确匹配，非 500）。"""
        with iso_agent.IsolatedAgent(
            PORT_NO_ENGINE, block_modules=["pdfplumber", "pypdf"], name="no_engine"
        ) as agent:
            client = agent.client()
            try:
                response = iso_agent.ingest_file(
                    client, "ascii1.pdf", self.pdf_ascii.read_bytes(),
                    harness.random_doc_id("doc_noeng"),
                )
                self.assertEqual(response.status_code, 400, response.text)
                body = response.json()
                self.assertEqual(body.get("code"), "UNSUPPORTED_FORMAT", body)
                self.assertNotIn("Traceback", response.text, "错误响应不得暴露堆栈")
                print(f"[EVIDENCE][D1-01③/E4] Status=400 Body={response.text}")
            finally:
                client.close()

    # ------------------------------------------------------------------ T08 OCR 降级
    def test_08_scanned_pdf_degrades_without_ocr(self) -> None:
        """D1-03②/E1：无 tesseract 时扫描页 -> 200 + ``ocr=false`` + ``skippedPages>0``。"""
        doc_id = harness.random_doc_id("doc_scan")
        status, data, raw = self._ingest_pdf(self.pdf_scan, doc_id)
        self.assertEqual(status, 200, f"扫描件不得报错（E1 放行+标记）: {raw}")
        info = data.get("parserInfo") or {}
        self.assertFalse(info.get("ocr"), f"无 tesseract 时 ocr 必须为 false: {info}")
        self.assertGreater(int(info.get("skippedPages") or 0), 0,
                           f"无文字层页必须计入 skippedPages: {info}")
        self.assertGreater(int(data.get("chunkCount") or 0), 0, "其它页仍应正常入库")
        self.assertEqual(int(info.get("pagesProcessed") or 0), 2, info)
        print(f"[EVIDENCE][D1-03②/E1] Status=200 docId={doc_id} chunkCount={data.get('chunkCount')} "
              f"ocr={info.get('ocr')} skippedPages={info.get('skippedPages')} "
              f"pagesProcessed={info.get('pagesProcessed')}")

    # ------------------------------------------------------------------ T09 网关调用方
    def test_09_gateway_pdf_ingest_end_to_end(self) -> None:
        """调用方维度：经 Java 网关上传 PDF -> 200 且透传 ``parserInfo.engine``。"""
        doc_id = harness.random_doc_id("doc_gwpdf")
        content = self.pdf_marker.read_bytes()
        response = None
        for attempt in range(1, 4):
            response = self.gateway_client.post(
                "/api/v1/docs/ingest",
                files={"file": ("marker3.pdf", content, "application/pdf")},
                data={"docId": doc_id},
                headers=self.gateway_headers,
            )
            if response.status_code != 429:
                break
            # 令牌桶限流（60/min）：等待回补后重试，避免用例互相干扰导致假失败
            print(f"[WARN][gateway-ratelimit] 第 {attempt} 次返回 429，等待回补后重试")
            import time
            time.sleep(1.5)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body.get("code"), "OK", body)
        data = body.get("data") or {}
        info = data.get("parserInfo") or {}
        self.assertEqual(info.get("engine"), "pdfplumber", info)
        self.assertGreater(int(data.get("chunkCount") or 0), 0, data)
        print(f"[EVIDENCE][gateway-pdf-ingest] Status=200 docId={doc_id} "
              f"chunkCount={data.get('chunkCount')} parserInfo={iso_agent.dump(info)}")

    # ------------------------------------------------------------------ T10 损坏 PDF
    def test_10_corrupt_pdf_returns_400_without_stacktrace(self) -> None:
        """E5：损坏 PDF -> 400 INVALID_PARAM，message 不含 ``Traceback``（非 500）。"""
        response = self.client.post(
            "/internal/ingest",
            files={"file": ("broken.pdf", b"%PDF-1.4 not really a pdf body", "application/pdf")},
            data={"docId": harness.random_doc_id("doc_broken")},
        )
        self.assertNotEqual(response.status_code, 500, f"不得 500: {response.text}")
        self.assertEqual(response.status_code, 400, response.text)
        body = response.json()
        self.assertEqual(body.get("code"), "INVALID_PARAM", body)
        self.assertNotIn("Traceback", response.text, "错误响应不得暴露堆栈")
        print(f"[EVIDENCE][E5] Status=400 Body={response.text[:400]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
