"""分批规划与部分成功累积（DESIGN_INCREMENT §2.1 #2 / D1-05）。

本模块只做纯计算与结果聚合，不触碰任何可选库，便于单测与回放。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.models import ParserInfo

#: ``BATCH_PAGES`` 非法时的兜底批大小（与 config 默认值一致）
DEFAULT_BATCH_PAGES = 50


def _positive_batch_pages(batch_pages: int) -> int:
    """归一化批大小：非正整数回退 ``DEFAULT_BATCH_PAGES``。"""
    try:
        value = int(batch_pages)
    except (TypeError, ValueError):
        return DEFAULT_BATCH_PAGES
    return value if value > 0 else DEFAULT_BATCH_PAGES


@dataclass
class BatchFailure:
    """单批/单页失败记录；``reason`` 只放短原因，**不含堆栈**（PRD E5/E7）。"""

    batch: int = 0
    page: Optional[int] = None
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"batch": int(self.batch), "page": self.page, "reason": self.reason}


class BatchPlanner:
    """分批纯函数：``ceil(页数 / 每批页数)``，返回 1 起闭区间列表。"""

    @staticmethod
    def plan(total_pages: int, batch_pages: int = DEFAULT_BATCH_PAGES) -> List[Tuple[int, int]]:
        """把总页数切成连续的 ``(start, end)`` 闭区间（1 起）。

        Args:
            total_pages: 总页数；<= 0 返回空列表。
            batch_pages: 每批页数；非正数回退 50。

        Returns:
            ``[(1,50), (51,100), (101,120)]`` 形态的区间列表。

        Examples:
            >>> BatchPlanner.plan(120, 50)
            [(1, 50), (51, 100), (101, 120)]
            >>> BatchPlanner.plan(0, 50)
            []
        """
        try:
            total = int(total_pages)
        except (TypeError, ValueError):
            return []
        if total <= 0:
            return []
        size = _positive_batch_pages(batch_pages)
        ranges: List[Tuple[int, int]] = []
        start = 1
        while start <= total:
            end = min(start + size - 1, total)
            ranges.append((start, end))
            start = end + 1
        return ranges


@dataclass
class BatchOutcome:
    """解析结果累积器：块 + 失败批 + 表格对齐 + 跳过页，最终产出 ``ParserInfo``。"""

    blocks: List[Any] = field(default_factory=list)
    page_count: int = 0
    batch_size: int = DEFAULT_BATCH_PAGES
    batches: int = 0
    failed_batches: int = 0
    skipped_pages: int = 0
    pages_processed: int = 0
    table_count: int = 0
    table_aligned: bool = True
    ocr_used: bool = False
    failures: List[BatchFailure] = field(default_factory=list)

    # ------------------------------------------------------------------ 累积
    def add_blocks(self, blocks: Sequence[Any]) -> None:
        """追加一批成功产出的块。"""
        self.blocks.extend(blocks or [])

    def add_pages_processed(self, count: int) -> None:
        """累加已成功解析的页数（含无文字层页）。"""
        try:
            self.pages_processed += max(0, int(count))
        except (TypeError, ValueError):
            return

    def add_skipped_pages(self, count: int = 1) -> None:
        """累加"无文字层且未 OCR"的跳过页数。"""
        try:
            self.skipped_pages += max(0, int(count))
        except (TypeError, ValueError):
            return

    def add_tables(self, count: int, aligned: bool = True) -> None:
        """累加表格数与对齐状态（任一表错位 ⇒ 整体 ``table_aligned=False``）。"""
        try:
            self.table_count += max(0, int(count))
        except (TypeError, ValueError):
            pass
        if not aligned:
            self.table_aligned = False

    def mark_ocr(self) -> None:
        """标记本次解析确实用到了 OCR。"""
        self.ocr_used = True

    def add_failure(self, batch: int, reason: str, page: Optional[int] = None) -> None:
        """记录一次失败（每记录一条即 ``failed_batches += 1``，对应 PRD E7）。"""
        self.failed_batches += 1
        self.failures.append(BatchFailure(batch=batch, page=page, reason=reason))

    # ------------------------------------------------------------------ 产出
    @property
    def partial(self) -> bool:
        """是否部分成功（``failed_batches > 0``）。"""
        return self.failed_batches > 0

    def to_parser_info(
        self,
        file_format: str,
        engine: str,
        ocr: Optional[bool] = None,
    ) -> ParserInfo:
        """汇总为 ``ParserInfo``（camelCase 输出见 ``ParserInfo.to_dict``）。"""
        return ParserInfo(
            format=file_format,
            engine=engine,
            ocr=self.ocr_used if ocr is None else bool(ocr),
            pages_processed=self.pages_processed,
            batches=self.batches,
            failed_batches=self.failed_batches,
            table_count=self.table_count,
            table_aligned=self.table_aligned,
            skipped_pages=self.skipped_pages,
            partial=self.partial,
            page_count=self.page_count,
            batch_size=self.batch_size,
            failures=[item.to_dict() for item in self.failures],
        )
