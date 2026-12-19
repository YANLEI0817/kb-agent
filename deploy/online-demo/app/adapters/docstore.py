"""元数据/原文存储适配器：标准库 SQLite（基线）与 MySQL（real，惰性导入）。

包含工单存储 MockTicketStore / MySQLTicketStore（以 requestId 幂等）。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import get_logger
from app.core.models import Chunk, content_hash, utc_now
from app.core.ports import DocStore, TicketStore

logger = get_logger(__name__)

_SAMPLE_EMPLOYEES = [
    (1, "张伟", "研发部", "后端工程师", 18000),
    (2, "李娜", "研发部", "算法工程师", 22000),
    (3, "王强", "人事部", "HRBP", 15000),
    (4, "赵敏", "人事部", "招聘经理", 16500),
    (5, "陈静", "财务部", "会计", 14000),
    (6, "刘洋", "财务部", "财务经理", 20000),
]

_TABLE_RE = re.compile(r"\b(?:from|join)\s+([`\"\[]?[\w.]+[`\"\]]?)", re.IGNORECASE)


def validate_select_sql(sql: str, allowlist: List[str]) -> str:
    """SQL 安全校验：仅白名单 SELECT、禁止多语句/注释，表名需在 allowlist。"""
    statement = (sql or "").strip()
    if not re.match(r"^select\s", statement, re.IGNORECASE):
        raise ValueError("仅允许 SELECT 查询")
    if ";" in statement or "--" in statement or "/*" in statement or "*/" in statement:
        raise ValueError("禁止多语句或 SQL 注释")
    normalized_allow = {name.strip().lower().strip("`\"[]") for name in allowlist}
    tables = [_clean_table(match) for match in _TABLE_RE.findall(statement)]
    if not tables:
        raise ValueError("未识别到查询表")
    for table in tables:
        if table.lower() not in normalized_allow:
            raise ValueError(f"表不在白名单: {table}")
    return statement


def _clean_table(name: str) -> str:
    """清理表名修饰符号。"""
    return name.strip().strip("`\"[]").split()[0]


def _safe_params(sql: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """仅保留 SQL 中出现的 :name 绑定参数（全部走绑定，不拼接值）。"""
    names = set(re.findall(r":([A-Za-z_][A-Za-z0-9_]*)", sql))
    result: Dict[str, Any] = {}
    for name in names:
        value = (params or {}).get(name)
        if isinstance(value, (str, int, float, bool, type(None))):
            result[name] = value
        else:
            raise ValueError(f"参数类型不支持: {name}")
    return result


class SQLiteDocStore(DocStore):
    """标准库 sqlite3 实现：CREATE TABLE IF NOT EXISTS + INSERT OR IGNORE 幂等。"""

    def __init__(self, db_path: str) -> None:
        self._path = str(Path(db_path))
        self._lock = threading.RLock()
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        # 先在 main 库建表并播种；kb_demo.employees 在 _connect() 中按连接惰性挂载。
        with sqlite3.connect(self._path, timeout=10.0) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    title TEXT DEFAULT '',
                    source TEXT DEFAULT '',
                    content_hash TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    locator_json TEXT NOT NULL DEFAULT '{}',
                    content_hash TEXT NOT NULL DEFAULT '',
                    source TEXT DEFAULT '',
                    title TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id, seq)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS employees (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    dept TEXT NOT NULL,
                    title TEXT NOT NULL,
                    salary INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id TEXT PRIMARY KEY,
                    request_id TEXT UNIQUE NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            if conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0:
                conn.executemany(
                    "INSERT OR IGNORE INTO employees(id, name, dept, title, salary) VALUES (?, ?, ?, ?, ?)",
                    _SAMPLE_EMPLOYEES,
                )

    def _connect(self) -> sqlite3.Connection:
        """新连接并挂载 kb_demo.employees（SQL 白名单模板使用全限定名）。

        SQLite 不允许视图跨库引用 main，因此在附加的内存库中维护只读副本；
        每次连接按 main.employees 当前内容刷新，保证 SQL 模板
        "SELECT ... FROM kb_demo.employees WHERE dept = :dept" 可直接使用。
        """
        conn = sqlite3.connect(self._path, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("ATTACH DATABASE ':memory:' AS kb_demo")
        has_employees = conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='employees'"
        ).fetchone()
        if has_employees:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS kb_demo.employees "
                "(id INTEGER, name TEXT, dept TEXT, title TEXT, salary INTEGER)"
            )
            conn.execute("DELETE FROM kb_demo.employees")
            conn.execute("INSERT INTO kb_demo.employees SELECT * FROM main.employees")
        return conn

    def exists(self, doc_id: str, content_hash_value: str) -> bool:
        """同 docId 且内容哈希相同 -> 重复入库。"""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM documents WHERE doc_id = ? AND content_hash = ?",
                (doc_id, content_hash_value),
            ).fetchone()
            return row is not None

    def save(
        self,
        doc_id: str,
        chunks: List[Chunk],
        meta: Dict[str, Any],
        content_hash_value: str,
    ) -> bool:
        """幂等 upsert；返回 True 表示新写入，False 表示重复。"""
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO documents"
                "(doc_id, title, source, content_hash, chunk_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    doc_id,
                    str(meta.get("title") or ""),
                    str(meta.get("source") or ""),
                    content_hash_value,
                    len(chunks),
                    utc_now(),
                ),
            )
            inserted = cursor.rowcount > 0
            if not inserted:
                return False
            for seq, chunk in enumerate(chunks):
                conn.execute(
                    "INSERT OR REPLACE INTO chunks"
                    "(chunk_id, doc_id, seq, text, locator_json, content_hash, source, title) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        chunk.chunk_id,
                        doc_id,
                        seq,
                        chunk.text,
                        json.dumps(chunk.locator.to_dict(), ensure_ascii=False),
                        chunk.content_hash or content_hash(chunk.text),
                        chunk.source,
                        chunk.title,
                    ),
                )
            logger.info(
                "docstore.save",
                extra={"docId": doc_id, "chunkIds": [chunk.chunk_id for chunk in chunks]},
            )
            return True

    def stored_chunks(self):
        """启动时按文档、序号顺序读取，避免逐片段开连接。"""
        with self._connect() as conn:
            for row in conn.execute(
                "SELECT chunk_id, doc_id, text, locator_json, content_hash, source, title "
                "FROM chunks ORDER BY doc_id, seq"
            ):
                yield self._chunk_from_row(row)

    @staticmethod
    def _chunk_from_row(row: sqlite3.Row) -> Chunk:
        return Chunk.from_dict({
            "chunkId": row["chunk_id"], "docId": row["doc_id"], "text": row["text"],
            "locator": json.loads(row["locator_json"] or "{}"),
            "contentHash": row["content_hash"], "source": row["source"], "title": row["title"],
        })

    def get_chunk(self, doc_id: str, chunk_id: str) -> Optional[Chunk]:
        """凭 (docId, chunkId) 取回原文片段（逐字一致）。"""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT chunk_id, doc_id, text, locator_json, content_hash, source, title "
                "FROM chunks WHERE doc_id = ? AND chunk_id = ?",
                (doc_id, chunk_id),
            ).fetchone()
            if row is None:
                return None
            return self._chunk_from_row(row)

    def get_doc(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """读取文档元信息。"""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT doc_id, title, source, content_hash, chunk_count, created_at "
                "FROM documents WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "docId": row["doc_id"],
                "title": row["title"],
                "source": row["source"],
                "contentHash": row["content_hash"],
                "chunkCount": row["chunk_count"],
                "createdAt": row["created_at"],
            }

    def list_documents(self, limit: int = 100) -> List[Dict[str, Any]]:
        """按入库时间倒序列出文档元信息（最多 limit 条，上限 500）。"""
        safe_limit = max(1, min(500, int(limit or 100)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT doc_id, title, source, content_hash, chunk_count, created_at "
                "FROM documents ORDER BY created_at DESC, doc_id ASC LIMIT ?",
                (safe_limit,),
            ).fetchall()
            return [
                {
                    "docId": row["doc_id"],
                    "title": row["title"],
                    "source": row["source"],
                    "contentHash": row["content_hash"],
                    "chunkCount": row["chunk_count"],
                    "createdAt": row["created_at"],
                }
                for row in rows
            ]

    def query_select(self, sql: str, params: Dict[str, Any], allowlist: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """执行白名单 SELECT，全部参数绑定，返回字典列表。"""
        from app.config import get_settings  # noqa: PLC0415 - 避免配置模块循环依赖

        statement = validate_select_sql(sql, allowlist or get_settings().sql_table_allowlist)
        bindings = _safe_params(statement, params)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(statement, bindings)
            return [dict(row) for row in cursor.fetchall()]


class MySQLDocStore(DocStore):
    """MySQL real 适配器；pymysql 仅在此类构造时惰性导入。"""

    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str,
    ) -> None:
        try:
            import pymysql  # noqa: PLC0415 - 惰性导入
        except ImportError as exc:  # pragma: no cover
            logger.warning(
                "pymysql dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "docstore"},
            )
            raise
        self._pymysql = pymysql
        self._conn_kwargs = {
            "host": host,
            "port": int(port),
            "user": user,
            "password": password,
            "database": database,
            "charset": "utf8mb4",
            "autocommit": True,
        }
        with self._connect() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "CREATE TABLE IF NOT EXISTS documents ("
                    "doc_id VARCHAR(64) PRIMARY KEY, title VARCHAR(512) DEFAULT '', "
                    "source VARCHAR(512) DEFAULT '', content_hash VARCHAR(64) NOT NULL, "
                    "chunk_count INT NOT NULL DEFAULT 0, created_at VARCHAR(64) NOT NULL)"
                )
                cursor.execute(
                    "CREATE TABLE IF NOT EXISTS chunks ("
                    "chunk_id VARCHAR(96) PRIMARY KEY, doc_id VARCHAR(64) NOT NULL, "
                    "seq INT NOT NULL, text LONGTEXT NOT NULL, locator_json TEXT, "
                    "content_hash VARCHAR(64), source VARCHAR(512), title VARCHAR(512))"
                )
                cursor.execute(
                    "CREATE TABLE IF NOT EXISTS tickets ("
                    "ticket_id VARCHAR(64) PRIMARY KEY, request_id VARCHAR(128) UNIQUE, "
                    "payload LONGTEXT, created_at VARCHAR(64))"
                )
                cursor.execute(
                    "CREATE TABLE IF NOT EXISTS employees ("
                    "id INT PRIMARY KEY, name VARCHAR(128), dept VARCHAR(128), "
                    "title VARCHAR(128), salary INT)"
                )
                cursor.executemany(
                    "INSERT IGNORE INTO employees(id, name, dept, title, salary) VALUES (%s,%s,%s,%s,%s)",
                    _SAMPLE_EMPLOYEES,
                )

    def _connect(self) -> Any:
        """建立 MySQL 连接。"""
        return self._pymysql.connect(**self._conn_kwargs)

    def exists(self, doc_id: str, content_hash_value: str) -> bool:
        """同 docId + 哈希一致 -> 重复。"""
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM documents WHERE doc_id=%s AND content_hash=%s",
                (doc_id, content_hash_value),
            )
            return cursor.fetchone() is not None

    def save(
        self,
        doc_id: str,
        chunks: List[Chunk],
        meta: Dict[str, Any],
        content_hash_value: str,
    ) -> bool:
        """INSERT IGNORE 幂等保存。"""
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "INSERT IGNORE INTO documents(doc_id,title,source,content_hash,chunk_count,created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (
                    doc_id,
                    str(meta.get("title") or ""),
                    str(meta.get("source") or ""),
                    content_hash_value,
                    len(chunks),
                    utc_now(),
                ),
            )
            inserted = cursor.rowcount > 0
            if not inserted:
                return False
            for seq, chunk in enumerate(chunks):
                cursor.execute(
                    "INSERT IGNORE INTO chunks"
                    "(chunk_id,doc_id,seq,text,locator_json,content_hash,source,title) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        chunk.chunk_id,
                        doc_id,
                        seq,
                        chunk.text,
                        json.dumps(chunk.locator.to_dict(), ensure_ascii=False),
                        chunk.content_hash,
                        chunk.source,
                        chunk.title,
                    ),
                )
            return True

    def get_chunk(self, doc_id: str, chunk_id: str) -> Optional[Chunk]:
        """按复合键取回片段。"""
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT chunk_id,doc_id,text,locator_json,content_hash,source,title "
                "FROM chunks WHERE doc_id=%s AND chunk_id=%s",
                (doc_id, chunk_id),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return Chunk(
                chunk_id=row[0],
                doc_id=row[1],
                text=row[2],
                locator=Chunk.from_dict({"locator": json.loads(row[3] or "{}")}).locator,
                content_hash=row[4] or "",
                source=row[5] or "",
                title=row[6] or "",
            )

    def get_doc(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """读取文档元信息。"""
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT doc_id,title,source,content_hash,chunk_count,created_at "
                "FROM documents WHERE doc_id=%s",
                (doc_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return {
                "docId": row[0],
                "title": row[1],
                "source": row[2],
                "contentHash": row[3],
                "chunkCount": row[4],
                "createdAt": row[5],
            }

    def list_documents(self, limit: int = 100) -> List[Dict[str, Any]]:
        """按入库时间倒序列出文档元信息（最多 limit 条，上限 500）。"""
        safe_limit = max(1, min(500, int(limit or 100)))
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT doc_id,title,source,content_hash,chunk_count,created_at "
                "FROM documents ORDER BY created_at DESC, doc_id ASC LIMIT %s",
                (safe_limit,),
            )
            rows = cursor.fetchall()
        return [
            {
                "docId": row[0],
                "title": row[1],
                "source": row[2],
                "contentHash": row[3],
                "chunkCount": row[4],
                "createdAt": row[5],
            }
            for row in rows
        ]

    def query_select(self, sql: str, params: Dict[str, Any], allowlist: Optional[List[str]] = None) -> Dict[str, Any]:
        """MySQL 侧由 executor 生成 %s 绑定 SQL；这里执行。"""
        statement = (sql or "").strip()
        if not re.match(r"^select\s", statement, re.IGNORECASE) or ";" in statement:
            raise ValueError("仅允许单条 SELECT 查询")
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(statement, tuple((params or {}).values()))
            columns = [column[0] for column in cursor.description or []]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]


class MockTicketStore(TicketStore):
    """本地 SQLite tickets 表落库；同 requestId 幂等返回同一 ticketId。"""

    def __init__(self, db_path: str) -> None:
        self._path = str(Path(db_path))
        self._lock = threading.RLock()
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path, timeout=10.0) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS tickets ("
                "ticket_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, "
                "payload TEXT NOT NULL, created_at TEXT NOT NULL)"
            )

    def create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """幂等创建工单。"""
        request_id = str(payload.get("requestId") or payload.get("request_id") or "")
        if not request_id:
            request_id = "req_" + uuid.uuid4().hex
        with self._lock, sqlite3.connect(self._path, timeout=10.0) as conn:
            existing = conn.execute(
                "SELECT ticket_id FROM tickets WHERE request_id = ?", (request_id,)
            ).fetchone()
            if existing:
                return {
                    "ticketId": existing[0],
                    "requestId": request_id,
                    "status": "CREATED",
                    "duplicate": True,
                }
            ticket_id = "ticket_" + uuid.uuid4().hex[:10]
            conn.execute(
                "INSERT OR IGNORE INTO tickets(ticket_id, request_id, payload, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    ticket_id,
                    request_id,
                    json.dumps(payload, ensure_ascii=False),
                    utc_now(),
                ),
            )
            logger.info("ticket.create", extra={"requestId": request_id, "toolName": "ticket_create"})
            return {
                "ticketId": ticket_id,
                "requestId": request_id,
                "status": "CREATED",
                "duplicate": False,
            }


class MySQLTicketStore(TicketStore):
    """MySQL 工单存储；pymysql 惰性导入。"""

    def __init__(self, host: str, port: int, user: str, password: str, database: str) -> None:
        try:
            import pymysql  # noqa: PLC0415 - 惰性导入
        except ImportError as exc:  # pragma: no cover
            logger.warning(
                "pymysql dependency missing",
                extra={"fallback_reason": "missing_dependency", "toolName": "ticketstore"},
            )
            raise
        self._pymysql = pymysql
        self._conn_kwargs = {
            "host": host,
            "port": int(port),
            "user": user,
            "password": password,
            "database": database,
            "charset": "utf8mb4",
            "autocommit": True,
        }
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE IF NOT EXISTS tickets ("
                "ticket_id VARCHAR(64) PRIMARY KEY, request_id VARCHAR(128) UNIQUE, "
                "payload LONGTEXT, created_at VARCHAR(64))"
            )

    def _connect(self) -> Any:
        """建立 MySQL 连接。"""
        return self._pymysql.connect(**self._conn_kwargs)

    def create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """INSERT IGNORE 幂等创建；重复时返回既有 ticketId。"""
        request_id = str(payload.get("requestId") or payload.get("request_id") or "")
        if not request_id:
            request_id = "req_" + uuid.uuid4().hex
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT ticket_id FROM tickets WHERE request_id=%s", (request_id,)
            )
            existing = cursor.fetchone()
            if existing:
                return {
                    "ticketId": existing[0],
                    "requestId": request_id,
                    "status": "CREATED",
                    "duplicate": True,
                }
            ticket_id = "ticket_" + uuid.uuid4().hex[:10]
            cursor.execute(
                "INSERT IGNORE INTO tickets(ticket_id,request_id,payload,created_at) VALUES (%s,%s,%s,%s)",
                (
                    ticket_id,
                    request_id,
                    json.dumps(payload, ensure_ascii=False),
                    utc_now(),
                ),
            )
            return {
                "ticketId": ticket_id,
                "requestId": request_id,
                "status": "CREATED",
                "duplicate": False,
            }
