"""独立端口 Agent 进程 + 内部 HTTP 辅助（增量用例隔离基础设施）。

为什么需要本模块（而不是复用 ``tests/harness.py`` 的 8001 进程）：

* 部分增量断言必须在**进程级配置**下验证：``MAX_CONCURRENT_EMBED=1``、
  ``MEMORY_LIMIT_MB=1``、``INTENT_CONFIDENCE_THRESHOLD=0.99``。
  这些值若直接改 8001，会污染既有 42 例，且重启会清空内存向量库。
* 另有两类断言必须**屏蔽可选库**（``pdfplumber`` 回退 / 双引擎皆缺 /
  ``psutil`` 缺失），只能在子进程启动前把模块置为 ``sys.modules[name] = None``。

因此本模块为每个场景拉起「独立端口 + 独立 sqlite」的 uvicorn 子进程，
用例结束即回收，绝不触碰 8001/8080 的共享进程与数据库。

设计约束：
    * 子进程环境剔除 ``HTTP_PROXY/HTTPS_PROXY``（本机代理会劫持 127.0.0.1）；
    * 客户端统一 ``trust_env=False`` + ``Connection: close``（同 harness 的伪影规避）；
    * 启动失败时把子进程日志尾部带进异常消息，避免"只看到超时"。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

import httpx

from tests import harness

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"
LOG_DIR = ROOT / "tests" / "logs"

INTERNAL_TOKEN = harness.INTERNAL_TOKEN
INTERNAL_HEADERS = {"X-Internal-Token": INTERNAL_TOKEN}

#: 必须剔除的代理环境变量（否则 127.0.0.1 会被代理劫持）
_PROXY_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def clean_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """返回剔除代理变量后的环境副本，并合并 ``extra``。"""
    env = {key: value for key, value in os.environ.items() if key not in _PROXY_KEYS}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    for key, value in (extra or {}).items():
        env[str(key)] = str(value)
    return env


def port_free(port: int) -> bool:
    """端口是否可绑定（True = 空闲）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def wait_until(predicate: Callable[[], bool], timeout: float, reason: str,
               interval: float = 0.2) -> None:
    """轮询等待谓词为真；超时抛 ``RuntimeError``（消息含原因）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise RuntimeError("等待超时：" + reason)


def internal_client(base_url: str, timeout: float = 120.0) -> httpx.Client:
    """构造带内部 Token 的客户端（禁代理、短连接）。"""
    return httpx.Client(
        base_url=base_url.rstrip("/"),
        headers={**INTERNAL_HEADERS, "Connection": "close"},
        trust_env=False,
        timeout=timeout,
    )


def dump(obj: Any) -> str:
    """把对象序列化为单行 JSON（打印证据用，避免超长 dict repr）。"""
    try:
        return json.dumps(obj, ensure_ascii=False)
    except Exception:  # pragma: no cover - 兜底
        return str(obj)


# ---------------------------------------------------------------------------
# 内部 HTTP 辅助（模块级，任意 client 均可用）
# ---------------------------------------------------------------------------
def health(client: httpx.Client) -> Dict[str, Any]:
    """GET /internal/health 的 ``data``。"""
    response = client.get("/internal/health")
    assert response.status_code == 200, response.text
    return response.json().get("data") or {}


def ingest_file(
    client: httpx.Client,
    filename: str,
    content: bytes,
    doc_id: str,
    content_type: str = "application/pdf",
) -> httpx.Response:
    """以 multipart 上传文件到 ``/internal/ingest``。"""
    return client.post(
        "/internal/ingest",
        files={"file": (filename, content, content_type)},
        data={"docId": doc_id, "title": Path(filename).stem, "source": filename},
    )


def ingest_text(client: httpx.Client, doc_id: str, text: str,
                title: str = "") -> httpx.Response:
    """以 JSON text 形式入库。"""
    return client.post(
        "/internal/ingest",
        json={
            "docId": doc_id,
            "text": text,
            "meta": {"title": title or doc_id, "source": doc_id},
        },
    )


def retrieve(client: httpx.Client, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """POST /internal/retrieve，返回 ``chunks``。"""
    response = client.post("/internal/retrieve", json={"query": query, "topK": int(top_k)})
    assert response.status_code == 200, response.text
    return (response.json().get("data") or {}).get("chunks") or []


def get_chunk(client: httpx.Client, doc_id: str, chunk_id: str) -> httpx.Response:
    """GET /internal/docs/{docId}/chunks/{chunkId}（chunkId 需百分号编码）。"""
    return client.get(
        f"/internal/docs/{quote(doc_id, safe='')}/chunks/{quote(chunk_id, safe='')}"
    )


def all_chunks(client: httpx.Client, doc_id: str, count: int) -> List[Dict[str, Any]]:
    """按 ``#c0000..#cNNNN`` 顺序取回全部 chunk（用于 locator / 唯一性校验）。"""
    chunks: List[Dict[str, Any]] = []
    for index in range(count):
        chunk_id = f"{doc_id}#c{index:04d}"
        response = get_chunk(client, doc_id, chunk_id)
        assert response.status_code == 200, (
            f"chunk 不存在: {chunk_id} -> {response.status_code} {response.text[:200]}"
        )
        chunks.append(response.json().get("data") or {})
    return chunks


def invoke(
    client: httpx.Client,
    question: str,
    fault_inject: Optional[Sequence[str]] = None,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    """POST /internal/agent/invoke，返回 ``data``。"""
    payload: Dict[str, Any] = {
        "question": question,
        "sessionId": session_id or harness.random_session(),
    }
    if fault_inject is not None:
        payload["faultInject"] = list(fault_inject)
    response = client.post("/internal/agent/invoke", json=payload)
    assert response.status_code == 200, response.text
    return response.json().get("data") or {}


def chat(client: httpx.Client, question: str, top_k: int = 3
         ) -> Tuple[int, List[Dict[str, Any]]]:
    """POST /internal/chat/stream，返回 ``(status, events)``。"""
    status, _content_type, events, _first, _total = harness.post_sse(
        client,
        "/internal/chat/stream",
        {"question": question, "sessionId": harness.random_session(), "topK": top_k},
        INTERNAL_HEADERS,
    )
    return status, events


# ---------------------------------------------------------------------------
# 独立 Agent 进程
# ---------------------------------------------------------------------------
_LAUNCHER_TEMPLATE = """\
import sys

# 子进程的 sys.path[0] 是脚本所在临时目录，必须显式把 agent/ 放到首位，
# 否则 uvicorn 的 "app.main:app" 无法导入（ModuleNotFoundError: app）。
sys.path.insert(0, {agent_dir!r})

# 屏蔽可选库：置 None 后 __import__ 抛 ImportError，等价于"未安装"
for _name in {blocked!r}:
    sys.modules[_name] = None

import uvicorn

uvicorn.run(
    "app.main:app",
    host="127.0.0.1",
    port={port},
    log_level="info",
    access_log=False,
)
"""


class IsolatedAgent:
    """独立端口 + 独立 sqlite 的 Agent 子进程（上下文管理器）。"""

    def __init__(
        self,
        port: int,
        env: Optional[Dict[str, str]] = None,
        block_modules: Sequence[str] = (),
        name: str = "iso",
        timeout: float = 120.0,
    ) -> None:
        """记录启动参数（不启动进程）。

        Args:
            port: 监听端口（必须空闲）。
            env: 追加的环境变量（如 ``MEMORY_LIMIT_MB=1``）。
            block_modules: 启动前置为 ``sys.modules[name] = None`` 的模块名。
            name: 日志/临时目录标识。
            timeout: 就绪等待秒数。
        """
        self._port = int(port)
        self._extra_env = dict(env or {})
        self._block_modules = tuple(block_modules)
        self._name = name
        self._timeout = float(timeout)
        self._proc: Optional[subprocess.Popen] = None
        self._log_handle: Any = None
        self._log_path: Path = LOG_DIR / f"iso_{name}_{port}.log"
        self._workdir: Path = Path()
        self.base_url = f"http://127.0.0.1:{port}"

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> "IsolatedAgent":
        """启动子进程并等待 ``/`` 就绪。"""
        if not port_free(self._port):
            raise RuntimeError(f"端口 {self._port} 已被占用，无法启动独立 Agent（{self._name}）")
        self._workdir = Path(tempfile.mkdtemp(prefix=f"qa_iso_{self._name}_"))
        env = {
            "RAG_MODE": "memory",
            "INTERNAL_TOKEN": INTERNAL_TOKEN,
            "AGENT_SQLITE_PATH": str(self._workdir / "kb.sqlite3"),
            "LOG_LEVEL": "INFO",
        }
        env.update(self._extra_env)
        if self._block_modules:
            launcher = self._workdir / "launch_agent.py"
            launcher.write_text(
                _LAUNCHER_TEMPLATE.format(
                    blocked=list(self._block_modules), port=self._port,
                    agent_dir=str(AGENT_DIR),
                ),
                encoding="utf-8",
            )
            command = [sys.executable, str(launcher)]
        else:
            command = [
                sys.executable, "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(self._port), "--log-level", "info",
            ]
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._log_handle = self._log_path.open("w", encoding="utf-8", buffering=1)
        self._proc = subprocess.Popen(
            command,
            cwd=str(AGENT_DIR),
            env=clean_env(env),
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            shell=False,
        )
        try:
            # 就绪或进程提前退出，二者取其先（避免进程已崩仍死等满 timeout）
            wait_until(
                lambda: self._ready() or not self._alive(),
                self._timeout,
                f"{self._name} 就绪(port={self._port})",
            )
        except RuntimeError as exc:
            self.stop()
            raise RuntimeError(f"{exc}\n--- 子进程日志尾部({self._log_path}) ---\n{self.log_tail()}")
        if not self._ready():
            self.stop()
            raise RuntimeError(
                f"{self._name} 提前退出(code={self._proc.returncode if self._proc else 'n/a'})"
                f"\n--- 日志尾部 ---\n{self.log_tail()}"
            )
        return self

    def stop(self) -> None:
        """终止子进程并等待端口释放。"""
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        if self._log_handle is not None:
            self._log_handle.flush()
            self._log_handle.close()
            self._log_handle = None
        wait_until(lambda: port_free(self._port), 20, f"端口 {self._port} 释放")

    def __enter__(self) -> "IsolatedAgent":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    # ------------------------------------------------------------------ 观测
    def _alive(self) -> bool:
        """子进程是否仍存活。"""
        return self._proc is not None and self._proc.poll() is None

    def _ready(self) -> bool:
        try:
            response = httpx.get(self.base_url + "/", timeout=1.0, trust_env=False)
            return response.status_code == 200 and response.json().get("service") == "kb-agent"
        except Exception:
            return False

    def log_tail(self, lines: int = 40) -> str:
        """返回日志最后 N 行（诊断用）。"""
        try:
            content = self._log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return "<无日志>"
        return "\n".join(content[-lines:])

    def client(self, timeout: float = 180.0) -> httpx.Client:
        """带内部 Token 的客户端。"""
        return internal_client(self.base_url, timeout=timeout)
