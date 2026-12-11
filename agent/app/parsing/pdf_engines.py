"""PDF 解析引擎抽象与能力探测（pdfplumber 优先 / pypdf 回退）。

硬约束（DESIGN_INCREMENT §1.3 / §11.4）：本模块与 ``parsing/ocr.py`` 是**唯一**
允许 ``import pdfplumber / pypdf / pytesseract`` 的位置。所有可选库一律惰性导入，
``try/except ImportError`` 必须回退而非抛出；唯一例外是双引擎全缺 →
``UnsupportedFormatError``（HTTP 400 ``UNSUPPORTED_FORMAT``）。

设计要点：
    * 按批读取页范围（``start_page``/``end_page``），单次 ``open`` + 逐页流转，
      避免 ``bytes -> 全量 document`` 导致的全量文本驻留（DESIGN N2 / F5）。
    * 表格由 pdfplumber 的 ``extract_tables`` 提供；pypdf 无此能力，
      故 ``supports_tables=False``，``parserInfo.tableCount`` 自然为 0。
    * 表格列对齐（短行补空、超长并入末列）在本模块完成，供 parser 直接成块。
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.config import Settings, get_logger, get_settings
from app.core.models import ApiError, ErrorCode

logger = get_logger(__name__)


class UnsupportedFormatError(ApiError):
    """文件不在解析白名单，或该格式所需的可选解析库全部缺失（HTTP 400）。

    本类在 v1 中定义于 ``parser.py``；增量实现下沉到本模块（因为引擎探测发生在此处），
    ``parser.py`` 仍以同名 re-export，保证既有 ``from app.parsing.parser import
    UnsupportedFormatError`` 用法不变。
    """

    def __init__(self, extension: str, reason: str = "") -> None:
        super().__init__(
            code=ErrorCode.UNSUPPORTED_FORMAT,
            message=f"不支持的文件格式: .{extension}" + (f"（{reason}）" if reason else ""),
            status_code=400,
        )


class PdfEngineError(Exception):
    """PDF 无法打开/整体解析失败（加密、损坏、非 PDF 字节）。

    Attributes:
        reason: 面向用户的短原因（**不含堆栈**，满足 PRD E5）。
    """

    def __init__(self, reason: str = "PDF 解析失败") -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class PageContent:
    """单页解析结果：页码（1 起）+ 文本 + 原始表格（未规整）。"""

    page: int = 1
    text: str = ""
    tables: List[List[List[str]]] = field(default_factory=list)


@dataclass
class PageFailure:
    """单页失败记录（畸形页不阻断整批，计入 ``failedBatches``/``failures``）。"""

    page: int = 0
    reason: str = ""


@dataclass
class PageBatch:
    """一批页的解析结果：成功页 + 失败页。"""

    pages: List[PageContent] = field(default_factory=list)
    failures: List[PageFailure] = field(default_factory=list)


@dataclass
class AlignedTable:
    """规整后的表格：表头 + 数据行（已按表头列数对齐）。"""

    header: List[str] = field(default_factory=list)
    rows: List[List[str]] = field(default_factory=list)
    col_count: int = 0
    aligned: bool = True


def _module_available(module_name: str) -> bool:
    """探测可选库是否可导入（``sys.modules[name] = None`` 亦会被判定为不可用）。"""
    try:
        __import__(module_name)
        return True
    except Exception:  # ImportError / 其它安装残缺异常一律视为不可用
        return False


def _cell_text(value: Any) -> str:
    """把单元格值转为去首尾空白的字符串（None -> 空串）。"""
    if value is None:
        return ""
    return str(value).strip()


def align_table(rows: Optional[Sequence[Sequence[Any]]]) -> AlignedTable:
    """按表头列数对齐表格行（PRD E6 / 决策 M）。

    规则：
        * 表头 = 第一行；数据行 = 其余行。
        * 短行在尾部补空串；超长行把多余单元格以空格并入末列。
        * 任一行长度 ≠ 表头列数 ⇒ ``aligned=False``（``parserInfo.tableAligned``）。

    Args:
        rows: pdfplumber ``extract_tables()`` 的单表结构（行 × 列的字符串矩阵）。

    Returns:
        ``AlignedTable``；空表返回 ``col_count=0, aligned=True``。
    """
    if not rows:
        return AlignedTable(header=[], rows=[], col_count=0, aligned=True)
    header = [_cell_text(cell) for cell in (rows[0] or [])]
    col_count = len(header)
    if col_count == 0:
        return AlignedTable(header=[], rows=[], col_count=0, aligned=True)
    data_rows: List[List[str]] = []
    aligned = True
    for raw_row in rows[1:]:
        cells = [_cell_text(cell) for cell in (raw_row or [])]
        if len(cells) != col_count:
            aligned = False
            if len(cells) < col_count:
                cells = cells + [""] * (col_count - len(cells))
            else:
                head_part = cells[: col_count - 1]
                tail_part = " ".join(part for part in cells[col_count - 1 :] if part)
                cells = head_part + [tail_part]
        data_rows.append(cells)
    return AlignedTable(header=header, rows=data_rows, col_count=col_count, aligned=aligned)


class PdfEngine:
    """PDF 引擎抽象基类：页数、页文本、页表格、页图渲染。"""

    name: str = "base"
    supports_tables: bool = False
    supports_ocr_render: bool = False

    # ------------------------------------------------------------------ 元信息
    def describe(self) -> Dict[str, Any]:
        """返回引擎能力快照，供 ``/internal/health.details.parser`` 使用。"""
        return {
            "engine": self.name,
            "tables": self.supports_tables,
            "ocrRender": self.supports_ocr_render,
        }

    # ------------------------------------------------------------------ 核心能力
    def page_count(self, data: bytes) -> int:
        """返回总页数。"""
        raise NotImplementedError

    def extract(
        self,
        data: bytes,
        start_page: int = 1,
        end_page: Optional[int] = None,
        want_tables: bool = True,
    ) -> PageBatch:
        """解析 ``[start_page, end_page]``（1 起、闭区间）的页文本与表格。

        Args:
            data: PDF 原始字节。
            start_page: 起始页（1 起）。
            end_page: 结束页（含）；None 表示到最后一页。
            want_tables: 是否抽取表格（``PDF_TABLE_EXTRACT``）。

        Returns:
            ``PageBatch``（成功页 + 失败页）。

        Raises:
            PdfEngineError: 文档整体无法打开（加密/损坏/非 PDF）。
        """
        raise NotImplementedError

    def page_texts(self, data: bytes, ranges: Tuple[int, int]) -> List[Tuple[int, str]]:
        """按页范围读取文本（类图契约方法，内部复用 ``extract``）。"""
        batch = self.extract(data, ranges[0], ranges[1], want_tables=False)
        return [(page.page, page.text) for page in batch.pages]

    def page_tables(self, data: bytes, ranges: Tuple[int, int]) -> List[Tuple[int, List[List[List[str]]]]]:
        """按页范围读取表格（类图契约方法，内部复用 ``extract``）。"""
        batch = self.extract(data, ranges[0], ranges[1], want_tables=True)
        return [(page.page, page.tables) for page in batch.pages]

    def render_page_png(self, data: bytes, page_no: int, resolution: int = 200) -> Optional[bytes]:
        """把单页渲染为 PNG 字节（供 OCR）；不支持时返回 None。"""
        return None


class PdfPlumberEngine(PdfEngine):
    """主引擎：pdfplumber（文本 + ``extract_tables`` + 页图渲染）。"""

    name = "pdfplumber"
    supports_tables = True
    supports_ocr_render = True

    @staticmethod
    def _open(data: bytes):
        """惰性打开 PDF（唯一允许 import pdfplumber 的位置之一）。"""
        import pdfplumber  # noqa: PLC0415 - 可选库惰性导入

        return pdfplumber.open(io.BytesIO(data))

    def page_count(self, data: bytes) -> int:
        try:
            with self._open(data) as pdf:
                return len(pdf.pages)
        except PdfEngineError:
            raise
        except Exception as exc:  # 加密/损坏/非 PDF
            logger.warning(
                "pdfplumber.page_count.failed",
                extra={"fallback_reason": type(exc).__name__, "toolName": "pdf_engines"},
            )
            raise PdfEngineError("PDF 解析失败（文档无法打开）") from exc

    def extract(
        self,
        data: bytes,
        start_page: int = 1,
        end_page: Optional[int] = None,
        want_tables: bool = True,
    ) -> PageBatch:
        batch = PageBatch()
        try:
            with self._open(data) as pdf:
                total = len(pdf.pages)
                first = max(1, int(start_page))
                last = total if end_page is None else min(total, int(end_page))
                # 单次 open + 逐页流转：只保留当前页对象，避免全量文本驻留
                for page_no in range(first, last + 1):
                    try:
                        page = pdf.pages[page_no - 1]
                        text = page.extract_text() or ""
                        tables: List[List[List[str]]] = []
                        if want_tables:
                            tables = page.extract_tables() or []
                        batch.pages.append(PageContent(page=page_no, text=text, tables=tables))
                    except Exception as exc:  # 畸形页：不阻断整批
                        batch.failures.append(
                            PageFailure(page=page_no, reason=f"页解析失败:{type(exc).__name__}")
                        )
        except PdfEngineError:
            raise
        except Exception as exc:
            logger.warning(
                "pdfplumber.extract.failed",
                extra={"fallback_reason": type(exc).__name__, "toolName": "pdf_engines"},
            )
            raise PdfEngineError("PDF 解析失败（文档无法打开）") from exc
        return batch

    def render_page_png(self, data: bytes, page_no: int, resolution: int = 200) -> Optional[bytes]:
        """用 pdfplumber 的 ``to_image`` 渲染单页；渲染依赖缺失时返回 None。"""
        try:
            from PIL import Image  # noqa: PLC0415 - pdfplumber 的间接依赖
        except Exception:
            logger.warning(
                "pdfplumber.render.unavailable",
                extra={"fallback_reason": "missing_dependency", "toolName": "pdf_engines"},
            )
            return None
        try:
            with self._open(data) as pdf:
                if page_no < 1 or page_no > len(pdf.pages):
                    return None
                rendered = pdf.pages[page_no - 1].to_image(resolution=resolution)
                image = rendered.original
                if not isinstance(image, Image.Image):
                    return None
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                return buffer.getvalue()
        except Exception as exc:
            logger.warning(
                "pdfplumber.render.failed",
                extra={"fallback_reason": type(exc).__name__, "toolName": "pdf_engines"},
            )
            return None


class PypdfEngine(PdfEngine):
    """回退引擎：pypdf（仅文本，无表格/无渲染）。"""

    name = "pypdf"
    supports_tables = False
    supports_ocr_render = False

    @staticmethod
    def _reader(data: bytes):
        """惰性构造 PdfReader（唯一允许 import pypdf 的位置之一）。"""
        from pypdf import PdfReader  # noqa: PLC0415 - 可选库惰性导入

        return PdfReader(io.BytesIO(data))

    def page_count(self, data: bytes) -> int:
        try:
            return len(self._reader(data).pages)
        except Exception as exc:
            logger.warning(
                "pypdf.page_count.failed",
                extra={"fallback_reason": type(exc).__name__, "toolName": "pdf_engines"},
            )
            raise PdfEngineError("PDF 解析失败（文档无法打开）") from exc

    def extract(
        self,
        data: bytes,
        start_page: int = 1,
        end_page: Optional[int] = None,
        want_tables: bool = True,
    ) -> PageBatch:
        batch = PageBatch()
        try:
            reader = self._reader(data)
            total = len(reader.pages)
            first = max(1, int(start_page))
            last = total if end_page is None else min(total, int(end_page))
            for page_no in range(first, last + 1):
                try:
                    text = reader.pages[page_no - 1].extract_text() or ""
                    # pypdf 无 extract_tables 能力：tables 恒为空
                    batch.pages.append(PageContent(page=page_no, text=text, tables=[]))
                except Exception as exc:
                    batch.failures.append(
                        PageFailure(page=page_no, reason=f"页解析失败:{type(exc).__name__}")
                    )
        except PdfEngineError:
            raise
        except Exception as exc:
            logger.warning(
                "pypdf.extract.failed",
                extra={"fallback_reason": type(exc).__name__, "toolName": "pdf_engines"},
            )
            raise PdfEngineError("PDF 解析失败（文档无法打开）") from exc
        return batch


class PdfEngineResolver:
    """按 ``PDF_PARSER`` 解析可用引擎链（pdfplumber 优先，pypdf 回退）。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._engines: Dict[str, PdfEngine] = {
            "pdfplumber": PdfPlumberEngine(),
            "pypdf": PypdfEngine(),
        }

    def availability(self) -> Dict[str, bool]:
        """返回各引擎的可导入状态（不抛异常）。"""
        return {
            "pdfplumber": _module_available("pdfplumber"),
            "pypdf": _module_available("pypdf"),
        }

    def resolve(self, settings: Optional[Settings] = None) -> List[PdfEngine]:
        """返回按优先级排列的可用引擎列表。

        规则（DESIGN §5 T-I02）：
            * ``PDF_PARSER=auto`` → ``[pdfplumber, pypdf]`` 逐个探测，缺失自动跳过；
            * 显式指定但缺失 → 回退另一引擎（``engine`` 字段如实报告实际引擎）；
            * 全部缺失 → 抛 ``UnsupportedFormatError``（HTTP 400）。

        Raises:
            UnsupportedFormatError: 两个引擎都无法导入。
        """
        cfg = settings or self._settings
        available = self.availability()
        preferred = (cfg.pdf_parser or "auto").strip().lower()
        order: List[str]
        if preferred == "pypdf":
            order = ["pypdf", "pdfplumber"]
        else:  # auto / pdfplumber / 任何非法值（config 已归一）均以 pdfplumber 优先
            order = ["pdfplumber", "pypdf"]
        engines = [self._engines[name] for name in order if available.get(name)]
        if not engines:
            logger.warning(
                "pdf_engines.unavailable",
                extra={"fallback_reason": "missing_dependency", "toolName": "pdf_engines"},
            )
            raise UnsupportedFormatError("pdf", "可选库 pdfplumber 与 pypdf 均未安装")
        if preferred in ("pdfplumber", "pypdf") and not available.get(preferred):
            logger.warning(
                "pdf_engines.preferred_missing",
                extra={
                    "fallback_reason": "preferred_engine_missing",
                    "toolName": "pdf_engines",
                    "detail": f"PDF_PARSER={preferred} 不可用，回退 {engines[0].name}",
                },
            )
        return engines


@dataclass
class PdfExtraction:
    """一次 PDF 抽取的完整结果（整篇，用于脚本级验收与评测）。"""

    engine: str = ""
    page_count: int = 0
    pages: List[PageContent] = field(default_factory=list)
    failures: List[PageFailure] = field(default_factory=list)


def extract_pdf(
    data: bytes,
    settings: Optional[Settings] = None,
    start_page: int = 1,
    end_page: Optional[int] = None,
    want_tables: bool = True,
) -> PdfExtraction:
    """便利函数：解析整个（或指定页范围的）PDF，返回逐页 ``(text, tables)`` 列表。

    优先 pdfplumber（含 ``extract_tables``），缺失回退 pypdf；两者皆缺抛
    ``UnsupportedFormatError``；引擎整体失败抛 ``PdfEngineError``。

    Args:
        data: PDF 原始字节。
        settings: 配置（缺省用全局单例）。
        start_page: 起始页（1 起）。
        end_page: 结束页（含）；None 表示到最后一页。
        want_tables: 是否抽取表格。

    Returns:
        ``PdfExtraction``（engine 为实际生效的引擎名）。
    """
    cfg = settings or get_settings()
    resolver = PdfEngineResolver(cfg)
    engines = resolver.resolve(cfg)
    last_error: Optional[PdfEngineError] = None
    for engine in engines:
        try:
            batch = engine.extract(data, start_page, end_page, want_tables=want_tables)
        except PdfEngineError as exc:
            last_error = exc
            logger.warning(
                "pdf_engines.engine_failed",
                extra={
                    "fallback_reason": "engine_error",
                    "toolName": "pdf_engines",
                    "detail": f"engine={engine.name} reason={exc.reason}",
                },
            )
            continue
        try:
            page_count = engine.page_count(data)
        except PdfEngineError:
            page_count = len(batch.pages)
        return PdfExtraction(
            engine=engine.name,
            page_count=page_count,
            pages=batch.pages,
            failures=batch.failures,
        )
    raise last_error or PdfEngineError("PDF 解析失败")
