"""内存监控：psutil 可选，超阈值只拦重量级入口，进程保持存活（D2-02 / E10/E11）。

状态语义（DESIGN_INCREMENT §3.5）：
    * ``status``  ∈ {UP, DOWN, DISABLED}
    * ``monitor`` ∈ {psutil, unavailable}

关键约束：``/internal/health`` 的**顶层 status 恒 UP**（进程存活即可观测），
内存压力只体现在 ``details.memory.status``（决策 D：拒绝重量级入口，
health/retrieve/chat 仍可用）。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.config import Settings, get_logger, get_settings
from app.core.models import ApiError, ErrorCode

logger = get_logger(__name__)

STATUS_UP = "UP"
STATUS_DOWN = "DOWN"
STATUS_DISABLED = "DISABLED"
MONITOR_PSUTIL = "psutil"
MONITOR_UNAVAILABLE = "unavailable"


def _import_psutil():
    """惰性导入 psutil；缺失/异常一律返回 None（不抛）。"""
    try:
        import psutil  # noqa: PLC0415 - 可选库惰性导入

        return psutil
    except Exception:  # ImportError / 安装残缺
        return None


class MemoryMonitor:
    """进程内存软阈值监控；psutil 缺失时自动降级为 ``unavailable``。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._psutil = _import_psutil()
        self._process = None
        if self._psutil is not None:
            try:
                self._process = self._psutil.Process()
            except Exception:  # pragma: no cover - 极端环境
                self._process = None
                self._psutil = None

    # ------------------------------------------------------------------ 能力
    def available(self) -> bool:
        """psutil 是否可用（即能否真实读数）。"""
        return self._psutil is not None and self._process is not None

    def enabled(self) -> bool:
        """监控是否生效：``MEMORY_CHECK_ENABLED`` 开启且阈值 > 0。"""
        return bool(self._settings.memory_monitor_enabled) and self.available()

    def usage_mb(self) -> float:
        """当前进程 RSS（MB）；不可读时返回 0.0。"""
        if not self.available():
            return 0.0
        try:
            info = self._process.memory_info()
            return round(float(info.rss) / (1024.0 * 1024.0), 2)
        except Exception:  # pragma: no cover - 进程信息瞬时不可读
            return 0.0

    # ------------------------------------------------------------------ 状态
    def status(self) -> Dict[str, Any]:
        """返回 ``{mB, limitMb, status, monitor, percent}``（health 子结构）。"""
        limit_mb = int(self._settings.memory_limit_mb)
        if not self._settings.memory_check_enabled:
            # E11 语义：检查被关闭 -> 不读数、不误报 DOWN
            return {
                "mB": 0.0,
                "limitMb": limit_mb,
                "status": STATUS_DISABLED,
                "monitor": MONITOR_UNAVAILABLE,
                "percent": 0.0,
            }
        if not self.available():
            return {
                "mB": 0.0,
                "limitMb": limit_mb,
                "status": STATUS_DISABLED,
                "monitor": MONITOR_UNAVAILABLE,
                "percent": 0.0,
            }
        used_mb = self.usage_mb()
        if limit_mb <= 0:
            # MEMORY_LIMIT_MB=0：关闭监控
            return {
                "mB": used_mb,
                "limitMb": limit_mb,
                "status": STATUS_DISABLED,
                "monitor": MONITOR_PSUTIL,
                "percent": 0.0,
            }
        exceeded = used_mb > limit_mb
        return {
            "mB": used_mb,
            "limitMb": limit_mb,
            "status": STATUS_DOWN if exceeded else STATUS_UP,
            "monitor": MONITOR_PSUTIL,
            "percent": round(used_mb / limit_mb * 100.0, 1),
        }

    def exceeded(self) -> bool:
        """当前是否已超阈值。"""
        return self.status()["status"] == STATUS_DOWN

    # ------------------------------------------------------------------ 守卫
    def guard(self, retry_after_ms: int = 1000) -> None:
        """内存超阈值时抛 503 ``DEP_UNAVAILABLE``；否则静默返回。

        Args:
            retry_after_ms: 建议客户端重试间隔（毫秒），随 503 一起返回。

        Raises:
            ApiError: ``code=DEP_UNAVAILABLE`` / HTTP 503，
                ``data={"memoryMb", "limitMb", "retryAfterMs"}``（PRD E10）。
        """
        snapshot = self.status()
        if snapshot["status"] != STATUS_DOWN:
            return
        logger.warning(
            "memory.guard.reject",
            extra={
                "toolName": "memory",
                "fallback_reason": "memory_limit_exceeded",
                "errorCode": ErrorCode.DEP_UNAVAILABLE.value,
                "memoryMb": snapshot["mB"],
                "detail": f"mB={snapshot['mB']} limitMb={snapshot['limitMb']}",
            },
        )
        raise ApiError(
            ErrorCode.DEP_UNAVAILABLE,
            (
                f"服务内存占用超过阈值（{snapshot['mB']}MB / {snapshot['limitMb']}MB），"
                "已拒绝新的入库任务，请稍后重试"
            ),
            status_code=503,
            data={
                "memoryMb": snapshot["mB"],
                "limitMb": snapshot["limitMb"],
                "retryAfterMs": int(retry_after_ms),
            },
        )
