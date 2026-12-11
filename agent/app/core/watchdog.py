"""进程级 watchdog（P1）：父进程探活并重启子进程（D2-05）。

用法（把 uvicorn 作为子进程交给 watchdog 监护）::

    WATCHDOG_ENABLED=true python -m app.core.watchdog --interval 10 -- \\
        python -m uvicorn app.main:app --host 0.0.0.0 --port 8001

实现约束：
    * psutil 缺失 → **自禁用并记录**（``monitor="unavailable"``），退化为直接执行
      子进程一次（不重启），绝不阻断启动。
    * ``WATCHDOG_ENABLED=false`` 时不启用（``status().enabled=False``），
      ``main.py`` 只登记状态、不 spawn 任何进程。
    * 本模块不 import psutil 于模块级（惰性导入），保证基线可 import。
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

from app.config import Settings, get_logger, get_settings

logger = get_logger(__name__)

MONITOR_PSUTIL = "psutil"
MONITOR_UNAVAILABLE = "unavailable"


def _import_psutil():
    """惰性导入 psutil；缺失返回 None。"""
    try:
        import psutil  # noqa: PLC0415 - 可选库惰性导入

        return psutil
    except Exception:
        return None


class ProcessWatchdog:
    """父进程监护器：子进程退出后按间隔重启，并累计重启次数。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._psutil = _import_psutil()
        self._enabled = bool(self._settings.watchdog_enabled) and self._psutil is not None
        self._interval_s = max(1, int(self._settings.watchdog_interval_s or 10))
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._restarts = 0
        self._child_pid: Optional[int] = None
        self._started_at: Optional[float] = None
        if self._settings.watchdog_enabled and self._psutil is None:
            logger.warning(
                "watchdog.self_disabled",
                extra={
                    "fallback_reason": "missing_dependency",
                    "toolName": "watchdog",
                    "detail": "WATCHDOG_ENABLED=true 但 psutil 缺失，watchdog 自禁用",
                },
            )

    # ------------------------------------------------------------------ 状态
    @property
    def enabled(self) -> bool:
        """watchdog 是否真正生效（配置开启且 psutil 可用）。"""
        return self._enabled

    @property
    def interval_s(self) -> int:
        """探活间隔（秒）。"""
        return self._interval_s

    def status(self) -> Dict[str, Any]:
        """返回 watchdog 状态快照（供日志/诊断，不进 health 契约）。"""
        with self._lock:
            return {
                "enabled": self._enabled,
                "monitor": MONITOR_PSUTIL if self._psutil is not None else MONITOR_UNAVAILABLE,
                "intervalS": self._interval_s,
                "restarts": self._restarts,
                "childPid": self._child_pid,
                "uptimeS": round(time.time() - self._started_at, 2) if self._started_at else 0.0,
            }

    def child_alive(self) -> bool:
        """子进程是否存活（psutil 不可用时按 pid 判断）。"""
        with self._lock:
            pid = self._child_pid
        if pid is None:
            return False
        if self._psutil is None:
            return False
        try:
            return self._psutil.pid_exists(pid) and self._psutil.Process(pid).is_running()
        except Exception:
            return False

    # ------------------------------------------------------------------ 监护
    def request_stop(self) -> None:
        """请求停止监护（当前子进程退出后不再重启）。"""
        self._stop.set()

    def supervise(
        self,
        command: Sequence[str],
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        max_restarts: Optional[int] = None,
    ) -> int:
        """监护子进程直到收到停止信号或达到重启上限。

        Args:
            command: 子进程命令（如 ``[sys.executable, "-m", "uvicorn", ...]``）。
            cwd: 子进程工作目录。
            env: 子进程环境变量（缺省继承当前进程）。
            max_restarts: 最大重启次数；None 表示不限。

        Returns:
            最后一次子进程退出码。
        """
        args: List[str] = [str(item) for item in command]
        if not args:
            raise ValueError("watchdog 需要非空子进程命令")
        child_env = dict(os.environ if env is None else env)
        self._started_at = time.time()
        if not self._enabled:
            # 自禁用/未开启：直接跑一次，不重启（不阻断启动）
            logger.info(
                "watchdog.passthrough",
                extra={
                    "toolName": "watchdog",
                    "fallback_reason": "disabled" if not self._settings.watchdog_enabled else "psutil_missing",
                    "detail": "watchdog 未启用，直接执行子进程一次",
                },
            )
            return subprocess.call(args, cwd=cwd, env=child_env)

        exit_code = 0
        while not self._stop.is_set():
            logger.info(
                "watchdog.spawn",
                extra={"toolName": "watchdog", "detail": " ".join(args)},
            )
            process = subprocess.Popen(args, cwd=cwd, env=child_env)
            with self._lock:
                self._child_pid = process.pid
            exit_code = self._wait_child(process)
            with self._lock:
                self._child_pid = None
            if self._stop.is_set():
                break
            with self._lock:
                self._restarts += 1
                restarts = self._restarts
            logger.warning(
                "watchdog.restart",
                extra={
                    "toolName": "watchdog",
                    "fallback_reason": "child_exited",
                    "detail": f"pid={process.pid} exitCode={exit_code} restarts={restarts}",
                },
            )
            if max_restarts is not None and restarts >= max_restarts:
                logger.error(
                    "watchdog.max_restarts",
                    extra={"toolName": "watchdog", "detail": f"restarts={restarts}"},
                )
                break
            # 间隔期内保持响应停止请求
            self._stop.wait(self._interval_s)
        return exit_code

    def _wait_child(self, process: "subprocess.Popen[Any]") -> int:
        """按 ``interval`` 轮询子进程，期间可被 ``request_stop`` 打断。"""
        while not self._stop.is_set():
            try:
                return process.wait(timeout=self._interval_s)
            except subprocess.TimeoutExpired:
                if not self._pid_alive(process.pid):
                    # 已被回收但仍返回超时：再取一次退出码
                    try:
                        return process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        return -1
                continue
        # 收到停止请求：终止子进程
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        return process.returncode if process.returncode is not None else -1

    def _pid_alive(self, pid: int) -> bool:
        """pid 是否仍存活（psutil 优先，缺失时用 os.kill(0) 兜底）。"""
        if self._psutil is not None:
            try:
                return self._psutil.pid_exists(pid)
            except Exception:
                return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 入口：``python -m app.core.watchdog --interval 10 -- <command...>``。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    interval: Optional[int] = None
    if "--interval" in arguments:
        index = arguments.index("--interval")
        try:
            interval = int(arguments[index + 1])
            del arguments[index:index + 2]
        except (IndexError, ValueError):
            print("用法: python -m app.core.watchdog [--interval N] -- <command...>", file=sys.stderr)
            return 2
    if "--" in arguments:
        arguments = arguments[arguments.index("--") + 1:]
    if not arguments:
        print("用法: python -m app.core.watchdog [--interval N] -- <command...>", file=sys.stderr)
        return 2
    settings = get_settings()
    if interval is not None:
        settings.watchdog_interval_s = max(1, interval)
    watchdog = ProcessWatchdog(settings)
    try:
        return watchdog.supervise(arguments)
    except KeyboardInterrupt:  # pragma: no cover - 交互式中断
        watchdog.request_stop()
        return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
