"""文档解析：按扩展名分派 PDF/DOCX/MD/TXT，产出带 locator 的文本段落。

增量要点（DESIGN_INCREMENT §5 T-I02）：
    * 中间结构由 ``(text, offset, paragraph)`` 三元组升级为 ``ParsedBlock``，
      承载真实页码 / 表格行列 / OCR 标记（决策 H）。
    * PDF 走 ``pdf_engines`` 引擎链（pdfplumber 优先 → pypdf 回退），按
      ``BATCH_PAGES`` 分批解析，单批异常不阻断其余批（D1-05 / E7）。
    * 表格按**行粒度**成块，文本模板 ``"表头1 | 表头2\\n值1 | 值2"``（决策 I / IU5）。
    * 无文字层页：OCR 可用则 OCR，否则计入 ``skippedPages``，绝不阻断（E1/E2）。
    * ``parse_document()`` 返回 ``ParseOutcome(documents, ParserInfo)``；
      ``parse()`` 保留 v1 签名只返回 documents（向后兼容）。
    * **TXT/MD/DOCX 分支的文本产出逐字不变**（42 例回归硬约束，§8.2 R2）。
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import Settings, get_logger, get_settings
from app.core.models import ApiError, Document, ErrorCode, Locator, ParserInfo
from app.parsing.batcher import BatchOutcome, BatchPlanner
from app.parsing.ocr import OcrAdapter
from app.parsing.pdf_engines import (
    PdfEngine,
    PdfEngineError,
    PdfEngineResolver,
    UnsupportedFormatError,
    align_table,
)

logger = get_logger(__name__)

#: 表格行块文本模板的分隔符（决策 IU5）
TABLE_CELL_SEPARATOR = " | "


@dataclass
class ParsedBlock:
    """解析中间块：文本 + 页码 + 偏移 + 段落序号 + 表格行列 + OCR 标记（决策 H）。"""

    text: str = ""
    page: int = 1
    offset: int = 0
    paragraph: int = 0
    table: Optional[int] = None
    row: Optional[int] = None
    col: Optional[int] = None
    ocr: bool = False

    def to_locator(self) -> Locator:
        """映射为 ``Locator``（``start`` 恒 0、``end`` 为块文本长度，与 v1 一致）。"""
        return Locator(
            page=self.page or 1,
            offset=self.offset,
            paragraph=self.paragraph,
            start=0,
            end=len(self.text),
            table=self.table,
            row=self.row,
            col=self.col,
            ocr=self.ocr,
        )


@dataclass
class ParseOutcome:
    """``parse_document()`` 的返回值：文档段落 + 解析可观测信息。"""

    documents: List[Document] = field(default_factory=list)
    info: ParserInfo = field(default_factory=ParserInfo)


class Parser:
    """按扩展名分派解析器；TXT/MD 无需可选库。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._formats = {item.strip().lower().lstrip(".") for item in self._settings.parse_formats}
        self._resolver = PdfEngineResolver(self._settings)
        self._planner = BatchPlanner()
        self._ocr = OcrAdapter(self._settings)

    # ================================================================== 公共入口
    def parse(
        self,
        data: bytes,
        filename: str,
        doc_id: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> List[Document]:
        """解析文件字节流为带 locator 的 Document 列表（v1 兼容签名）。"""
        return self.parse_document(data, filename, doc_id, meta).documents

    def parse_document(
        self,
        data: bytes,
        filename: str,
        doc_id: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> ParseOutcome:
        """解析文件并返回 ``ParseOutcome(documents, ParserInfo)``。

        Raises:
            UnsupportedFormatError: 扩展名不在白名单，或 PDF 双引擎皆缺（400）。
            ApiError: PDF 损坏/加密（400 INVALID_PARAM）或无可用内容（400 INVALID_PARAM）。
        """
        extension = Path(filename or "").suffix.lower().lstrip(".")
        if extension not in self._formats:
            raise UnsupportedFormatError(extension or "unknown")
        metadata = dict(meta or {})
        source = str(metadata.get("source") or filename)
        title = str(metadata.get("title") or Path(filename or "").stem)

        if extension in ("txt", "md"):
            blocks = self._parse_plain(data, markdown=extension == "md")
            info = self._plain_info(extension, "plain")
        elif extension == "pdf":
            outcome = BatchOutcome()
            blocks, engine_name = self._parse_pdf(data, doc_id, outcome)
            info = outcome.to_parser_info("pdf", engine_name)
        elif extension == "docx":
            blocks = self._parse_docx(data)
            info = self._plain_info(extension, "docx")
        else:  # pragma: no cover - 白名单已覆盖全部分支
            raise UnsupportedFormatError(extension)

        documents = self._to_documents(blocks, doc_id, source, title, metadata)
        if extension == "pdf" and not documents:
            # E8：全批失败 / 无可用内容 -> 400 INVALID_PARAM（非 500）
            logger.warning(
                "parser.no_content",
                extra={
                    "docId": doc_id,
                    "toolName": "parser",
                    "errorCode": ErrorCode.INVALID_PARAM.value,
                    "detail": f"pdf batches={info.batches} failed={info.failed_batches}",
                },
            )
            raise ApiError(
                ErrorCode.INVALID_PARAM,
                "文档无可解析内容",
                data=info.to_dict(),
            )
        logger.info(
            "parser.parsed",
            extra={
                "docId": doc_id,
                "toolName": "parser",
                "detail": (
                    f"format={extension} engine={info.engine} paragraphs={len(documents)} "
                    f"batches={info.batches} failed={info.failed_batches} "
                    f"tables={info.table_count} skipped={info.skipped_pages} ocr={info.ocr}"
                ),
            },
        )
        return ParseOutcome(documents=documents, info=info)

    def parse_text(self, text: str, doc_id: str, meta: Optional[Dict[str, Any]] = None) -> List[Document]:
        """直接解析纯文本（v1 兼容签名，供 text 入库入口复用）。"""
        return self.parse_text_document(text, doc_id, meta).documents

    def parse_text_document(
        self,
        text: str,
        doc_id: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> ParseOutcome:
        """直接解析纯文本并返回 ``ParseOutcome``（text 入库入口用，含 parserInfo）。"""
        metadata = dict(meta or {})
        blocks = self._plain_blocks(text or "")
        documents = self._to_documents(
            blocks,
            doc_id,
            str(metadata.get("source") or "inline-text"),
            str(metadata.get("title") or "inline-text"),
            metadata,
        )
        return ParseOutcome(documents=documents, info=self._plain_info("txt", "plain"))

    def describe(self) -> Dict[str, Any]:
        """返回解析能力快照，供 ``/internal/health.details.parser`` 使用。"""
        try:
            engines = self._resolver.resolve(self._settings)
            engine_name = engines[0].name if engines else "unavailable"
        except UnsupportedFormatError:
            engine_name = "unavailable"
        return {
            "pdfEngine": engine_name,
            "ocr": self._ocr.status().get("label", "unavailable"),
            "tableExtract": bool(self._settings.pdf_table_extract),
            "batchPages": int(self._settings.batch_pages),
        }

    # ================================================================== TXT / MD
    def _parse_plain(self, data: bytes, markdown: bool = False) -> List[ParsedBlock]:
        """TXT/MD：按空行分段，记录字符偏移（文本产出与 v1 逐字一致）。"""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("gbk", errors="replace")
        blocks = self._plain_blocks(text)
        if not markdown:
            return blocks
        # Markdown 常在引导句与清单之间留空行。将二者按原始字符范围合并，保留定位。
        merged: List[ParsedBlock] = []
        for block in blocks:
            if (merged and merged[-1].text.endswith(("：", ":"))
                    and re.match(r"(?:[-*+]|\d+[.)])\s+|\|", block.text)):
                prev = merged[-1]
                start = text.index(prev.text, prev.offset)
                end = text.index(block.text, block.offset) + len(block.text)
                prev.offset, prev.text = start, text[start:end]
            else:
                merged.append(block)
        return merged

    def _plain_blocks(self, text: str) -> List[ParsedBlock]:
        """把纯文本切成 ``ParsedBlock``（page 恒 1，与 v1 语义一致）。"""
        return [
            ParsedBlock(text=piece, page=1, offset=offset, paragraph=paragraph)
            for piece, offset, paragraph in self._split_paragraphs(text)
        ]

    # ================================================================== PDF
    def _parse_pdf(
        self,
        data: bytes,
        doc_id: str,
        outcome: BatchOutcome,
    ) -> Tuple[List[ParsedBlock], str]:
        """PDF：按 ``BATCH_PAGES`` 分批解析，返回 (块列表, 实际引擎名)。

        引擎链由 ``PdfEngineResolver`` 决定；第一个能打开文档的引擎生效。
        单批/单页异常只累加 ``failedBatches``/``failures``，其余批继续（E7）。

        Raises:
            UnsupportedFormatError: 双引擎皆缺（400）。
            ApiError: 所有引擎都无法打开文档（400 INVALID_PARAM，E5）。
        """
        cfg = self._settings
        engines = self._resolver.resolve(cfg)  # 双缺 -> UnsupportedFormatError
        last_error: Optional[PdfEngineError] = None
        for engine in engines:
            try:
                page_count = engine.page_count(data)
            except PdfEngineError as exc:
                last_error = exc
                continue
            outcome.page_count = page_count
            outcome.batch_size = cfg.batch_pages
            ranges = self._planner.plan(page_count, cfg.batch_pages)
            outcome.batches = len(ranges)
            blocks: List[ParsedBlock] = []
            for batch_index, (start_page, end_page) in enumerate(ranges, start=1):
                try:
                    batch = engine.extract(
                        data,
                        start_page,
                        end_page,
                        want_tables=cfg.pdf_table_extract,
                    )
                except PdfEngineError as exc:
                    outcome.add_failure(batch_index, f"批解析失败:{exc.reason}", page=start_page)
                    continue
                except Exception as exc:  # 引擎内部未预期异常也不阻断其余批
                    outcome.add_failure(
                        batch_index,
                        f"批解析失败:{type(exc).__name__}",
                        page=start_page,
                    )
                    continue
                blocks.extend(
                    self._page_blocks(engine, data, batch.pages, outcome, cfg)
                )
                outcome.add_pages_processed(len(batch.pages))
                for failure in batch.failures:
                    outcome.add_failure(batch_index, failure.reason, page=failure.page)
            if outcome.failed_batches and not blocks:
                logger.warning(
                    "parser.pdf.all_batches_failed",
                    extra={
                        "docId": doc_id,
                        "toolName": "parser",
                        "fallback_reason": "all_batches_failed",
                        "detail": f"batches={outcome.batches} failed={outcome.failed_batches}",
                    },
                )
            return blocks, engine.name
        raise ApiError(
            ErrorCode.INVALID_PARAM,
            "PDF 解析失败（文档无法打开）",
            data=outcome.to_parser_info("pdf", engines[-1].name if engines else "").to_dict(),
        ) from last_error

    def _page_blocks(
        self,
        engine: PdfEngine,
        data: bytes,
        pages: List[Any],
        outcome: BatchOutcome,
        cfg: Settings,
    ) -> List[ParsedBlock]:
        """把一批页转为块：先正文段落，再逐表逐行成块，无文字层页尝试 OCR。"""
        blocks: List[ParsedBlock] = []
        for page in pages:
            page_no = int(page.page or 1)
            text_blocks: List[ParsedBlock] = [
                ParsedBlock(text=piece, page=page_no, offset=offset, paragraph=paragraph)
                for piece, offset, paragraph in self._split_paragraphs(page.text or "")
                if piece.strip()
            ]
            next_paragraph = (
                max((item.paragraph for item in text_blocks), default=-1) + 1
                if text_blocks
                else 0
            )
            if text_blocks:
                blocks.extend(text_blocks)
            else:
                # 无文字层：OCR 可用则 OCR，否则计入 skippedPages（E1/E2）
                ocr_text = self._try_ocr(engine, data, page_no, cfg)
                if ocr_text:
                    blocks.append(
                        ParsedBlock(
                            text=ocr_text,
                            page=page_no,
                            offset=0,
                            paragraph=0,
                            ocr=True,
                        )
                    )
                    outcome.mark_ocr()
                    next_paragraph = 1
                else:
                    outcome.add_skipped_pages(1)
            # 表格：行粒度成块（决策 I / IU5）
            if not cfg.pdf_table_extract or not page.tables:
                continue
            for table_index, raw_table in enumerate(page.tables, start=1):
                aligned = align_table(raw_table)
                if aligned.col_count <= 0:
                    continue
                outcome.add_tables(1, aligned.aligned)
                header_line = TABLE_CELL_SEPARATOR.join(aligned.header)
                if not aligned.rows:
                    # 只有表头的表：整表一块，row=None（无数据行）
                    blocks.append(
                        ParsedBlock(
                            text=header_line,
                            page=page_no,
                            offset=0,
                            paragraph=next_paragraph,
                            table=table_index,
                            row=None,
                            col=aligned.col_count,
                        )
                    )
                    next_paragraph += 1
                    continue
                for row_index, row in enumerate(aligned.rows, start=1):
                    row_line = TABLE_CELL_SEPARATOR.join(row)
                    blocks.append(
                        ParsedBlock(
                            text=f"{header_line}\n{row_line}",
                            page=page_no,
                            offset=0,
                            paragraph=next_paragraph,
                            table=table_index,
                            row=row_index,
                            col=aligned.col_count,
                        )
                    )
                    next_paragraph += 1
        return blocks

    def _try_ocr(
        self,
        engine: PdfEngine,
        data: bytes,
        page_no: int,
        cfg: Settings,
    ) -> Optional[str]:
        """尝试对无文字层页做 OCR；不可用/失败一律返回 None（不抛异常）。"""
        if not self._ocr.enabled():
            return None
        if not getattr(engine, "supports_ocr_render", False):
            return None
        try:
            image_bytes = engine.render_page_png(data, page_no)
        except Exception:  # pragma: no cover - 渲染层已自带 try/except
            return None
        if not image_bytes:
            return None
        result = self._ocr.recognize(image_bytes, cfg.ocr_lang)
        return result.text

    # ================================================================== DOCX
    def _parse_docx(self, data: bytes) -> List[ParsedBlock]:
        """DOCX：python-docx 惰性导入，缺失时记为 UNSUPPORTED_FORMAT（文本产出不变）。"""
        try:
            from docx import Document as DocxDocument  # noqa: PLC0415 - 可选库
        except ImportError as exc:  # pragma: no cover
            logger.warning(
                "python-docx dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "parser"},
            )
            raise UnsupportedFormatError("docx", "可选库 python-docx 未安装") from exc
        document = DocxDocument(io.BytesIO(data))
        blocks: List[ParsedBlock] = []
        for paragraph_index, paragraph in enumerate(document.paragraphs):
            text = paragraph.text.strip()
            if text:
                blocks.append(ParsedBlock(text=text, page=1, offset=1, paragraph=paragraph_index))
        return blocks

    # ================================================================== 公共工具
    @staticmethod
    def _split_paragraphs(text: str) -> List[Tuple[str, int, int]]:
        """切分为 (文本, 在原文中的字符偏移, 段落序号)。**与 v1 逐字一致，禁止改动。**"""
        blocks: List[Tuple[str, int, int]] = []
        cursor = 0
        paragraph_index = 0
        for match in re.finditer(r"(?:\r?\n[ \t]*){2,}", text):
            chunk = text[cursor:match.start()].strip()
            if chunk:
                blocks.append((chunk, cursor, paragraph_index))
                paragraph_index += 1
            cursor = match.end()
        tail = text[cursor:].strip()
        if tail:
            blocks.append((tail, cursor, paragraph_index))
        if not blocks and text:
            blocks.append((text, 0, 0))
        return blocks

    @staticmethod
    def _to_documents(
        blocks: List[ParsedBlock],
        doc_id: str,
        source: str,
        title: str,
        meta: Dict[str, Any],
    ) -> List[Document]:
        """把 ``ParsedBlock`` 列表转为 ``Document`` 列表（页码贯通到 Locator）。"""
        documents: List[Document] = []
        for block in blocks:
            if not block.text:
                continue
            documents.append(
                Document(
                    doc_id=doc_id,
                    text=block.text,
                    locator=block.to_locator(),
                    source=source,
                    title=title,
                    meta=dict(meta),
                )
            )
        return documents

    def _plain_info(self, file_format: str, engine: str) -> ParserInfo:
        """非 PDF 格式的 ``ParserInfo``：单批、单页、无表格、无跳过页。"""
        return ParserInfo(
            format=file_format,
            engine=engine,
            ocr=False,
            pages_processed=1,
            batches=1,
            failed_batches=0,
            table_count=0,
            table_aligned=True,
            skipped_pages=0,
            partial=False,
            page_count=1,
            batch_size=int(self._settings.batch_pages),
            failures=[],
        )
