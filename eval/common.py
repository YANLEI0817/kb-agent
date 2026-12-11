"""评测公共设施：token 口径、JSONL 读写、内部 HTTP 客户端、语料离线分块、报告写出。

设计依据：DESIGN_INCREMENT §7.1–§7.5、PRD_INCREMENT D4-01..05 / E15 / E16 / E17。

**为什么要有离线分块（`offline_chunks`）**：`make_dataset.py` 需要在**不启动服务**的前提下
拿到真实 `chunkId`。做法是直接复用服务端同一条代码路径
（`Parser.parse_document` + `Chunker.chunk_many`），固定 `docId` + 确定性语料
⇒ 产出的 `{docId}#c{NNNN}` 与 `/internal/ingest` 入库后的 `chunkId` 逐字相同。
这**不是**用检索结果反推（避免循环论证），而是复算分块算法本身。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, NoReturn, Optional, Sequence, Tuple

import httpx

# ---------------------------------------------------------------------------
# 路径常量
# ---------------------------------------------------------------------------
EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
AGENT_DIR = ROOT / "agent"
CORPUS_DIR = EVAL_DIR / "corpus"
REPORTS_DIR = EVAL_DIR / "reports"
DATASET_PATH = EVAL_DIR / "dataset.jsonl"
MANIFEST_PATH = EVAL_DIR / "corpus_manifest.json"

# ---------------------------------------------------------------------------
# 评测口径常量（写入报告，禁止手改）
# ---------------------------------------------------------------------------
EVAL_TOP_K = 3
EVAL_TOKEN_SAMPLE_SIZE = 50
SAMPLE_SIZE_MIN = 200
TYPE_MIN = {"normal": 120, "table": 40, "cross_doc": 40}
TYPE_ORDER = ("normal", "table", "cross_doc")

TOKEN_POLICY = (
    "estimate_tokens(text) = ceil(cjk + other/4)，其中 "
    "cjk = 文本中 U+4E00–U+9FFF 汉字个数，other = len(text) - cjk。"
    "即中文 1 字符≈1 token、非中文 4 字符≈1 token（PRD Q4）。"
)

# ---------------------------------------------------------------------------
# 语料 docId 与文件映射（固定 docId 是 D4-05 确定性的前提，决策 IU9）
# ---------------------------------------------------------------------------
DOC_POLICY = "doc_eval_policy"
DOC_TABLE = "doc_eval_table"
DOC_CROSS_A = "doc_eval_cross_a"
DOC_CROSS_B = "doc_eval_cross_b"

#: docId -> (语料文件名, 用途说明)
CORPUS_SPEC: Dict[str, Tuple[str, str]] = {
    DOC_POLICY: ("policy.txt", "多段落制度文本，供 normal 题"),
    DOC_TABLE: ("table.pdf", "3 张 3×3 中文表格（CID 字体 STSong-Light），供 table 题"),
    DOC_CROSS_A: ("cross_a.pdf", "IT 运维管理规范，跨文档依据之一"),
    DOC_CROSS_B: ("cross_b.pdf", "安全生产管理规定，跨文档依据之二"),
}

DEFAULT_INTERNAL_TOKEN = "change-me-internal-token"
DEFAULT_BASE_URL = "http://127.0.0.1:8001"

CHUNK_ID_RE = re.compile(r"^doc_[A-Za-z0-9_]+#c\d{4}$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


# ---------------------------------------------------------------------------
# token 口径
# ---------------------------------------------------------------------------
def estimate_tokens(text: str) -> int:
    """按唯一口径折算 token 数。

    Args:
        text: 任意文本（``None`` 视为空串）。

    Returns:
        ``ceil(cjk + other/4)``；空文本返回 0。
    """
    value = text or ""
    cjk = len(_CJK_RE.findall(value))
    other = len(value) - cjk
    return int(math.ceil(cjk + other / 4.0))


def text_char_stats(text: str) -> Dict[str, int]:
    """返回 ``{chars, cjk, other, tokens}``，供报告中的字符折算抽验使用。"""
    value = text or ""
    cjk = len(_CJK_RE.findall(value))
    return {
        "chars": len(value),
        "cjk": cjk,
        "other": len(value) - cjk,
        "tokens": estimate_tokens(value),
    }


# ---------------------------------------------------------------------------
# JSONL / JSON 读写
# ---------------------------------------------------------------------------
def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """逐行读取 JSONL；空行跳过。

    Raises:
        FileNotFoundError: 文件不存在（调用方转退出码 2）。
        ValueError: 某行不是合法 JSON（消息含行号）。
    """
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as handle:
        for lineno, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno} JSON 解析失败: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError(f"{path}:{lineno} 行内容不是 JSON 对象")
            payload["__lineno__"] = lineno
            rows.append(payload)
    return rows


def write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> int:
    """写出 JSONL（UTF-8、ensure_ascii=False），返回行数。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            payload = {key: value for key, value in row.items() if key != "__lineno__"}
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            count += 1
    return count


def read_json(path: Path) -> Any:
    """读取 JSON 文件。"""
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload: Any) -> None:
    """写出缩进 2 空格的 JSON（UTF-8、不转义中文）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


# ---------------------------------------------------------------------------
# CLI 公共参数
# ---------------------------------------------------------------------------
def _has_option(parser: argparse.ArgumentParser, *flags: str) -> bool:
    """判断 argparse 是否已注册过某个选项（避免子命令重复定义时冲突）。"""
    actions = getattr(parser, "_option_string_actions", {})
    return any(flag in actions for flag in flags)


def add_common_args(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """给子命令挂上 ``--base-url`` / ``--internal-token`` 等公共参数。

    已存在的同名选项会被跳过，便于各脚本先声明自己的 ``--dataset`` 等参数。
    """
    if not _has_option(parser, "--base-url"):
        parser.add_argument("--base-url", default=DEFAULT_BASE_URL,
                            help=f"Python 内部服务地址（默认 {DEFAULT_BASE_URL}）")
    if not _has_option(parser, "--internal-token"):
        parser.add_argument("--internal-token",
                            default=os.environ.get("INTERNAL_TOKEN", DEFAULT_INTERNAL_TOKEN),
                            help="X-Internal-Token（默认取环境变量 INTERNAL_TOKEN）")
    if not _has_option(parser, "--dataset"):
        parser.add_argument("--dataset", default=str(DATASET_PATH),
                            help="dataset.jsonl 路径")
    if not _has_option(parser, "--corpus-dir"):
        parser.add_argument("--corpus-dir", default=str(CORPUS_DIR),
                            help="语料目录")
    if not _has_option(parser, "--top-k"):
        parser.add_argument("--top-k", type=int, default=EVAL_TOP_K,
                            help=f"评测检索 TopK（默认 {EVAL_TOP_K}）")
    if not _has_option(parser, "--verbose"):
        parser.add_argument("--verbose", action="store_true", help="打印逐题过程")
    return parser


# ---------------------------------------------------------------------------
# HTTP 客户端
# ---------------------------------------------------------------------------
def make_client(base_url: str, internal_token: str, timeout: float = 120.0) -> httpx.Client:
    """构造内部服务客户端。

    注意：本机 ``HTTP_PROXY`` 会劫持 127.0.0.1，必须 ``trust_env=False``；
    ``Connection: close`` 规避本机 httpx keep-alive 复用的 404 伪影。
    """
    return httpx.Client(
        base_url=base_url.rstrip("/"),
        headers={"X-Internal-Token": internal_token, "Connection": "close"},
        trust_env=False,
        timeout=timeout,
    )


class ServiceUnavailable(RuntimeError):
    """``/internal/health`` 探活失败（对应退出码 3）。"""


def ensure_service(client: httpx.Client) -> Dict[str, Any]:
    """探活 ``/internal/health``，失败抛 :class:`ServiceUnavailable`。"""
    try:
        response = client.get("/internal/health")
    except Exception as exc:  # 连接拒绝/超时
        raise ServiceUnavailable(f"无法连接 {client.base_url}/internal/health: {exc}") from exc
    if response.status_code != 200:
        raise ServiceUnavailable(
            f"/internal/health 返回 {response.status_code}: {response.text[:200]}"
        )
    return response.json().get("data") or {}


def unwrap(response: httpx.Response) -> Dict[str, Any]:
    """解包 ``{code,data,message}``；非 OK 抛 ``RuntimeError``。"""
    try:
        envelope = response.json()
    except Exception as exc:
        raise RuntimeError(f"响应不是 JSON（{response.status_code}）: {response.text[:200]}") from exc
    if response.status_code != 200 or envelope.get("code") != "OK":
        raise RuntimeError(
            f"接口返回异常 status={response.status_code} code={envelope.get('code')} "
            f"message={envelope.get('message')}"
        )
    return envelope.get("data") or {}


def ingest_file(
    client: httpx.Client,
    doc_id: str,
    path: Path,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """以 multipart 方式把语料文件灌入 ``/internal/ingest``，返回 ``data``。"""
    with open(path, "rb") as handle:
        content = handle.read()
    files = {"file": (path.name, content, _content_type(path.name))}
    data = {"docId": doc_id, "title": title or path.stem, "source": path.name}
    response = client.post("/internal/ingest", files=files, data=data)
    return unwrap(response)


def _content_type(filename: str) -> str:
    """按扩展名给 multipart 的 Content-Type（仅 PDF 需要显式声明）。"""
    lowered = filename.lower()
    if lowered.endswith(".pdf"):
        return "application/pdf"
    if lowered.endswith(".md"):
        return "text/markdown"
    return "text/plain"


def retrieve(client: httpx.Client, query: str, top_k: int = EVAL_TOP_K) -> List[Dict[str, Any]]:
    """调用 I3 ``/internal/retrieve``，返回 ``chunks`` 列表（含 chunkId/docId/text/score）。"""
    response = client.post("/internal/retrieve", json={"query": query, "topK": int(top_k)})
    data = unwrap(response)
    chunks = data.get("chunks") or []
    return [item for item in chunks if isinstance(item, dict)]


def chat_answer(client: httpx.Client, question: str, top_k: int = EVAL_TOP_K) -> str:
    """调用 I1 ``/internal/chat/stream`` 并取 ``result.answer``（用于 token 对比）。"""
    answer, _payload = chat_answer_with_payload(client, question, top_k)
    return answer


def chat_answer_with_payload(
    client: httpx.Client, question: str, top_k: int = EVAL_TOP_K
) -> Tuple[str, Dict[str, Any]]:
    """同 :func:`chat_answer`，额外返回 result 事件载荷。"""
    response = client.post(
        "/internal/chat/stream",
        json={"question": question, "topK": int(top_k)},
    )
    if response.status_code != 200:
        raise RuntimeError(f"chat/stream 返回 {response.status_code}: {response.text[:200]}")
    payload: Dict[str, Any] = {}
    for name, data in parse_sse(response.text):
        if name == "result":
            payload = data
    return str(payload.get("answer") or ""), payload


def parse_sse(text: str) -> List[Tuple[str, Dict[str, Any]]]:
    """解析 SSE 文本为 ``[(event, data), ...]``（兼容 ``event: x`` 与 ``event:x``）。"""
    events: List[Tuple[str, Dict[str, Any]]] = []
    for block in (text or "").split("\n\n"):
        name = ""
        payload: Dict[str, Any] = {}
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("event:"):
                name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                raw = line[len("data:"):].strip()
                try:
                    parsed = json.loads(raw)
                except Exception:
                    parsed = {}
                payload = parsed if isinstance(parsed, dict) else {}
        if name:
            events.append((name, payload))
    return events


# ---------------------------------------------------------------------------
# 语料离线分块（复用服务端同一条代码路径）
# ---------------------------------------------------------------------------
def ensure_agent_on_path() -> None:
    """把 ``agent/`` 加入 ``sys.path``，使 ``import app.*`` 可用。"""
    agent_path = str(AGENT_DIR)
    if agent_path not in sys.path:
        sys.path.insert(0, agent_path)


def corpus_paths(corpus_dir: Optional[Path] = None) -> Dict[str, Path]:
    """返回 ``docId -> 语料文件路径``（缺文件时该 docId 不出现）。"""
    base = Path(corpus_dir or CORPUS_DIR)
    result: Dict[str, Path] = {}
    for doc_id, (filename, _desc) in CORPUS_SPEC.items():
        candidate = base / filename
        if candidate.exists():
            result[doc_id] = candidate
    return result


def offline_chunks(corpus_dir: Optional[Path] = None) -> Dict[str, List[Dict[str, Any]]]:
    """离线解析 + 分块，返回 ``docId -> [{chunkId, docId, text, page, table, row, col}]``。

    与 ``/internal/ingest`` 完全同源：``Parser.parse_document`` + ``Chunker.chunk_many``
    （分块参数取 ``Settings.chunk_size / chunk_overlap``），因此 ``chunkId`` 逐字一致。

    Raises:
        FileNotFoundError: 语料目录为空或缺文件。
    """
    ensure_agent_on_path()
    from app.config import get_settings  # noqa: PLC0415 - 需先设置 sys.path
    from app.parsing.chunker import Chunker  # noqa: PLC0415
    from app.parsing.parser import Parser  # noqa: PLC0415

    settings = get_settings()
    parser = Parser(settings)
    chunker = Chunker()
    paths = corpus_paths(corpus_dir)
    if not paths:
        raise FileNotFoundError(
            f"语料目录 {Path(corpus_dir or CORPUS_DIR)} 为空，请先运行 python eval/make_corpus.py"
        )
    result: Dict[str, List[Dict[str, Any]]] = {}
    for doc_id, path in paths.items():
        data = path.read_bytes()
        outcome = parser.parse_document(
            data, path.name, doc_id, {"title": path.stem, "source": path.name}
        )
        chunks = chunker.chunk_many(
            outcome.documents, settings.chunk_size, settings.chunk_overlap
        )
        result[doc_id] = [
            {
                "chunkId": chunk.chunk_id,
                "docId": chunk.doc_id,
                "text": chunk.text,
                "page": chunk.locator.page,
                "table": chunk.locator.table,
                "row": chunk.locator.row,
                "col": chunk.locator.col,
                "source": chunk.source,
            }
            for chunk in chunks
        ]
    return result


def build_manifest(chunks_by_doc: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """把分块结果整理成 ``corpus_manifest.json`` 结构。"""
    return {
        "generatedBy": "eval/make_dataset.py",
        "docIds": sorted(chunks_by_doc),
        "totalChunks": sum(len(items) for items in chunks_by_doc.values()),
        "docs": {
            doc_id: [
                {
                    "chunkId": item["chunkId"],
                    "page": item["page"],
                    "table": item["table"],
                    "row": item["row"],
                    "col": item["col"],
                    "text": item["text"],
                }
                for item in items
            ]
            for doc_id, items in chunks_by_doc.items()
        },
    }


def sqlite_chunk_ids(sqlite_path: Optional[Path] = None) -> Dict[str, List[str]]:
    """（可选交叉校验）从服务端 sqlite ``chunks`` 表读出 ``docId -> [chunkId]``。

    仅在服务端已入库语料时有值；文件不存在/表不存在时返回空 dict，绝不抛异常。
    用途：`make_dataset.py` 打印「离线复算 vs 真实入库」一致性，不参与 chunkId 生成。
    """
    candidate = Path(sqlite_path or (AGENT_DIR / "data" / "kb.sqlite3"))
    if not candidate.exists():
        return {}
    try:
        import sqlite3  # noqa: PLC0415 - 仅此处需要

        with sqlite3.connect(str(candidate), timeout=5.0) as conn:
            rows = conn.execute(
                "SELECT doc_id, chunk_id FROM chunks WHERE doc_id LIKE 'doc_eval%' "
                "ORDER BY doc_id, seq"
            ).fetchall()
    except Exception:
        return {}
    grouped: Dict[str, List[str]] = {}
    for doc_id, chunk_id in rows:
        grouped.setdefault(str(doc_id), []).append(str(chunk_id))
    return grouped


# ---------------------------------------------------------------------------
# 报告写出
# ---------------------------------------------------------------------------
def now_iso() -> str:
    """当前 UTC 时间（秒级，``2026-01-01T00:00:00Z``）。"""
    from datetime import datetime, timezone  # noqa: PLC0415

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def ratio(numerator: int, denominator: int, digits: int = 4) -> float:
    """安全比例：分母为 0 时返回 0.0。"""
    if not denominator:
        return 0.0
    return round(numerator / denominator, digits)


def write_markdown(path: Path, text: str) -> None:
    """写出 Markdown 报告。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text.rstrip() + "\n")


def fail(message: str, code: int = 2) -> NoReturn:
    """打印错误到 stderr 并以指定退出码终止。"""
    print(f"[ERROR] {message}", file=sys.stderr)
    raise SystemExit(code)


def warn(message: str) -> None:
    """打印警告到 stderr（不影响退出码）。"""
    print(f"[WARN] {message}", file=sys.stderr)


def info(message: str) -> None:
    """打印信息到 stdout。"""
    print(f"[INFO] {message}")


def fmt_distribution(counts: Dict[str, int]) -> str:
    """把 ``{type: count}`` 格式化为 ``normal=120 table=41 cross_doc=40``。"""
    return " ".join(f"{name}={counts.get(name, 0)}" for name in TYPE_ORDER)
