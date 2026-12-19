"""测试基础设施：服务生命周期管理 + 真实 HTTP/SSE 调用辅助函数。

设计原则：
1. 全部测试通过真实 HTTP 入口驱动，不用 mock 替代调用链；
2. 本模块负责启动/停止必需的两个服务，测试结束后释放 8001/8080 端口；
3. 提供 SSE 流式与整段两种解析方式，用于验证「真流式」与 done 载荷。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"
GATEWAY_DIR = ROOT / "gateway"
JAR = GATEWAY_DIR / "target" / "kb-gateway.jar"
LOG_DIR = ROOT / "tests" / "logs"
# 测试专用 SQLite：每次导入清空，避免历次运行累积的文档污染向量召回与用例结果
RUN_DIR = ROOT / "tests" / ".run"
TEST_SQLITE = RUN_DIR / "kb.sqlite3"
RUN_DIR.mkdir(parents=True, exist_ok=True)
for _name in ("kb.sqlite3", "kb.sqlite3-journal"):
    try:
        (RUN_DIR / _name).unlink()
    except FileNotFoundError:
        pass

GW = "http://127.0.0.1:8080"
PY = "http://127.0.0.1:8001"

APP_ID = "demo-app"
APP_SECRET = "demo-secret-change-me"
AUTH_SECRET = "change-me-auth-secret"
# 与 Java application.yml 默认 INTERNAL_TOKEN 保持一致，两端必须相同
INTERNAL_TOKEN = "change-me-internal-token"

_processes: Dict[str, subprocess.Popen] = {}
_log_handles: Dict[str, Any] = {}


# ---------------------------------------------------------------------------
# 服务可用性探测
# ---------------------------------------------------------------------------
def agent_up() -> bool:
    try:
        response = httpx.get(PY + "/", timeout=0.6)
        return response.status_code == 200 and response.json().get("service") == "kb-agent"
    except Exception:
        return False


def gateway_up() -> bool:
    try:
        response = httpx.get(GW + "/actuator/health", timeout=0.6)
        return response.status_code == 200 and response.json().get("status") == "UP"
    except Exception:
        return False


def _wait_until(predicate, timeout: float, reason: str) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.25)
    raise RuntimeError("等待超时：" + reason)


def _start(name: str, command: List[str], cwd: Path, env_updates: Dict[str, str],
           ready, timeout: float) -> bool:
    """启动服务；若已在运行则复用。返回 True 表示本模块拥有该进程。"""
    if ready():
        return False
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / (name + ".log")
    log = log_path.open("w", encoding="utf-8", buffering=1)
    env = os.environ.copy()
    env.update(env_updates)
    proc = subprocess.Popen(
        command, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
        shell=False,
    )
    _processes[name] = proc
    _log_handles[name] = log
    try:
        _wait_until(lambda: proc.poll() is not None or ready(), timeout, name + " 启动")
    except RuntimeError:
        raise RuntimeError(f"{name} 启动超时，请查看日志 {log_path}")
    if proc.poll() is not None:
        raise RuntimeError(f"{name} 提前退出(code={proc.returncode})，请查看日志 {log_path}")
    return True


def start_agent() -> bool:
    return _start(
        "agent",
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
        AGENT_DIR,
        {"RAG_MODE": "memory", "INTERNAL_TOKEN": INTERNAL_TOKEN,
         "AGENT_SQLITE_PATH": str(TEST_SQLITE)},
        agent_up,
        timeout=45,
    )


def start_gateway() -> bool:
    return _start(
        "gateway",
        ["java", "-jar", str(JAR), "--server.port=8080"],
        GATEWAY_DIR,
        {
            "RAG_MODE": "memory",
            "INTERNAL_TOKEN": INTERNAL_TOKEN,
            "AUTH_SECRET": AUTH_SECRET,
            "APP_ID": APP_ID,
            "APP_SECRET": APP_SECRET,
            "AGENT_BASE_URL": PY,
            "GATEWAY_CACHE_MODE": "memory",
        },
        gateway_up,
        timeout=90,
    )


def ensure_services() -> None:
    start_agent()
    start_gateway()


def _stop(name: str) -> None:
    proc = _processes.pop(name, None)
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=6)
    log = _log_handles.pop(name, None)
    if log is not None:
        log.flush()
        log.close()


def stop_agent() -> None:
    _stop("agent")
    _wait_until(lambda: not agent_up(), 8, "agent 端口释放")


def stop_gateway() -> None:
    _stop("gateway")
    _wait_until(lambda: not gateway_up(), 10, "gateway 端口释放")


def stop_all() -> None:
    for name in list(_processes):
        _stop(name)


# ---------------------------------------------------------------------------
# HTTP 辅助
# ---------------------------------------------------------------------------
def new_client(base_url: str = GW, timeout: float = 30.0) -> httpx.Client:
    # 注意：本机 httpx 0.28.1 复用 keep-alive 连接时，第二次请求会被服务端判为 404
    # （标准库 http.client 同连接连续请求正常，故为客户端侧环境问题）。
    # 强制 Connection: close 规避该测试客户端伪影，不影响服务端行为。
    return httpx.Client(base_url=base_url, timeout=timeout,
                        headers={"Connection": "close"})


def issue_token(client: Optional[httpx.Client] = None) -> str:
    own = client is None
    client = client or new_client()
    try:
        response = client.post(
            "/api/v1/auth/token", json={"appId": APP_ID, "secret": APP_SECRET}
        )
    finally:
        if own:
            client.close()
    if response.status_code != 200:
        raise AssertionError(f"取 Token 失败: {response.status_code} {response.text}")
    return response.json()["data"]["accessToken"]


def auth_headers(token: str) -> Dict[str, str]:
    return {"Authorization": "Bearer " + token}


def random_doc_id(prefix: str = "doc_qa") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def random_session() -> str:
    return "sess_" + uuid.uuid4().hex[:16]


# ---------------------------------------------------------------------------
# SSE 解析
# ---------------------------------------------------------------------------
def parse_sse(text: str) -> List[Dict[str, Any]]:
    """解析整段 text/event-stream 文本为 [{event, data}, ...]。"""
    events: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("event:"):
            current["event"] = line[len("event:"):].strip()
        elif line.startswith("data:"):
            payload = line[len("data:"):].strip()
            try:
                current["data"] = json.loads(payload)
            except (ValueError, TypeError):
                current["data"] = payload
            if "event" in current:
                events.append(current)
                current = {}
        # 空行/注释行忽略；多行 data 的场景本系统未使用
    if "event" in current:
        events.append(current)
    return events


def post_sse(client: httpx.Client, path: str, payload: Dict[str, Any],
             headers: Dict[str, str], timeout: float = 30.0
             ) -> Tuple[int, str, List[Dict[str, Any]], Optional[float], str]:
    """整段读取 SSE（用于断言事件序列）。

    返回 (status, content_type, events, first_token_at, raw)；整段模式无首字时间，
    第 4 位固定 None，与 stream_sse 的返回值形状保持一致，避免调用方解包错误。
    """
    response = client.post(path, json=payload, headers=headers, timeout=timeout)
    events = parse_sse(response.text)
    return response.status_code, response.headers.get("content-type", ""), events, None, response.text


def stream_sse(client: httpx.Client, path: str, payload: Dict[str, Any],
               headers: Dict[str, str], timeout: float = 30.0
               ) -> Tuple[int, str, List[Dict[str, Any]], Optional[float], float]:
    """流式读取 SSE，记录首字（首个 token 事件）延迟与总耗时，验证非一次聚合。"""
    events: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    first_token_at: Optional[float] = None
    started = time.perf_counter()
    status = 0
    content_type = ""
    with client.stream("POST", path, json=payload, headers=headers, timeout=timeout) as response:
        status = response.status_code
        content_type = response.headers.get("content-type", "")
        for raw_line in response.iter_lines():
            line = raw_line.strip()
            if line.startswith("event:"):
                current["event"] = line[len("event:"):].strip()
            elif line.startswith("data:"):
                payload_text = line[len("data:"):].strip()
                try:
                    current["data"] = json.loads(payload_text)
                except (ValueError, TypeError):
                    current["data"] = payload_text
                if "event" in current:
                    event = current
                    current = {}
                    events.append(event)
                    if event["event"] == "token" and first_token_at is None:
                        first_token_at = time.perf_counter() - started
    total = time.perf_counter() - started
    return status, content_type, events, first_token_at, total


def event_data(events: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    for event in events:
        if event.get("event") == name:
            return event.get("data")
    return None


def events_of(events: List[Dict[str, Any]], name: str) -> List[Dict[str, Any]]:
    return [event for event in events if event.get("event") == name]
