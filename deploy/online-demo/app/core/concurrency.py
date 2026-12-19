"""向量化并发闸门：限制同时进行的 ``embedding.embed`` 调用数（D2-01 / E9）。

设计要点（DESIGN_INCREMENT §5 T-I03 / 决策 L）：
    * 用 ``threading.Semaphore`` 而非 asyncio 信号量：``embedding.embed`` 是同步
      阻塞调用，实际在 ``asyncio.to_thread`` 的工作线程里执行，用线程信号量才能
      真正限制并发度（asyncio 信号量在 to_thread 场景下不生效）。
    * ``peak`` 为**进程生命周期最大值**（IU7），因此不随请求重置；``MAX_CONCURRENT_EMBED=1``
      的断言必须在重启后测量。
    * 排队超时返回 ``False`` 并计入 ``timeouts``，由调用方转 503 ``DEP_UNAVAILABLE``
      + ``retryAfterMs``（E9）。
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional, Tuple

from app.config import Settings, get_logger, get_settings

logger = get_logger(__name__)


class ConcurrencyGate:
    """按信号量限制并发度的闸门，附带 ``current/peak/timeouts`` 统计。"""

    def __init__(
        self,
        limit: int = 2,
        queue_timeout_s: int = 30,
        settings: Optional[Settings] = None,
    ) -> None:
        """初始化闸门。

        Args:
            limit: 最大并发数（``MAX_CONCURRENT_EMBED``，1–16）；<=0 回退 1。
            queue_timeout_s: 等待信号量的最长排队时间（秒）；<=0 回退 30。
            settings: 配置（仅用于日志/兜底，可省略）。
        """
        self._settings = settings or get_settings()
        self._limit = max(1, int(limit or 1))
        self._queue_timeout_s = max(1, int(queue_timeout_s or 30))
        self._semaphore = threading.BoundedSemaphore(self._limit)
        self._lock = threading.Lock()
        self._current = 0
        self._peak = 0
        self._timeouts = 0
        self._acquired_total = 0
        self._released_total = 0
        self._last_wait_ms = 0.0

    # ------------------------------------------------------------------ 属性
    @property
    def limit(self) -> int:
        """信号量上限。"""
        return self._limit

    @property
    def queue_timeout_s(self) -> int:
        """默认排队超时（秒）。"""
        return self._queue_timeout_s

    @property
    def current(self) -> int:
        """当前持有者数量。"""
        with self._lock:
            return self._current

    @property
    def peak(self) -> int:
        """进程生命周期内的并发峰值。"""
        with self._lock:
            return self._peak

    @property
    def timeouts(self) -> int:
        """累计排队超时次数。"""
        with self._lock:
            return self._timeouts

    @property
    def last_wait_ms(self) -> float:
        """最近一次 acquire 的排队耗时（毫秒）。"""
        with self._lock:
            return self._last_wait_ms

    # ------------------------------------------------------------------ 获取/释放
    def acquire(self, timeout: Optional[float] = None) -> bool:
        """尝试获取一个并发名额。

        Args:
            timeout: 最长等待秒数；None 用 ``EMBED_QUEUE_TIMEOUT_S``。

        Returns:
            True 表示已获取（必须配对 ``release()``）；False 表示排队超时。
        """
        acquired, _ = self.acquire_timed(timeout)
        return acquired

    def acquire_timed(self, timeout: Optional[float] = None) -> Tuple[bool, float]:
        """获取并发名额并返回排队耗时。

        Args:
            timeout: 最长等待秒数；None 用 ``EMBED_QUEUE_TIMEOUT_S``。

        Returns:
            ``(是否获取成功, 排队耗时毫秒)``。
        """
        wait_s = float(self._queue_timeout_s if timeout is None else timeout)
        wait_s = max(0.0, wait_s)
        started = time.perf_counter()
        acquired = self._semaphore.acquire(timeout=wait_s)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        with self._lock:
            self._last_wait_ms = elapsed_ms
            if acquired:
                self._current += 1
                self._acquired_total += 1
                if self._current > self._peak:
                    self._peak = self._current
            else:
                self._timeouts += 1
        if not acquired:
            logger.warning(
                "concurrency.gate.timeout",
                extra={
                    "toolName": "embedding",
                    "fallback_reason": "queue_timeout",
                    "errorCode": "DEP_UNAVAILABLE",
                    "latencyMs": elapsed_ms,
                    "detail": f"limit={self._limit} waitMs={elapsed_ms}",
                },
            )
        return acquired, elapsed_ms

    def release(self) -> None:
        """释放一个并发名额（未持有时调用会抛 ValueError，属调用方缺陷）。"""
        self._semaphore.release()
        with self._lock:
            self._current = max(0, self._current - 1)
            self._released_total += 1

    @contextmanager
    def slot(self, timeout: Optional[float] = None) -> Iterator[bool]:
        """上下文管理器：成功获取则 yield True 并在退出时释放；超时 yield False。"""
        acquired, _ = self.acquire_timed(timeout)
        try:
            yield acquired
        finally:
            if acquired:
                self.release()

    # ------------------------------------------------------------------ 观测
    def snapshot(self) -> Dict[str, Any]:
        """返回可观测快照（``/internal/health.details.embed`` 直接使用）。"""
        with self._lock:
            return {
                "maxConcurrent": self._limit,
                "current": self._current,
                "peak": self._peak,
                "queueTimeouts": self._timeouts,
                "queueTimeoutS": self._queue_timeout_s,
                "acquiredTotal": self._acquired_total,
                "lastWaitMs": self._last_wait_ms,
            }

    def reset_peak(self) -> None:
        """把峰值重置为当前并发（仅供测试；生产不调用，IU7 要求进程级最大值）。"""
        with self._lock:
            self._peak = self._current
