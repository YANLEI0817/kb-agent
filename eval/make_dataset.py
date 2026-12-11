"""基于**已入库的真实 chunk** 生成约 200 条标注集 ``eval/dataset.jsonl``。

标注来源（PRD D4-01 / DESIGN_INCREMENT §7.2）：
    1. 先用 ``common.offline_chunks()`` 复算服务端同一条分块路径，得到真实
       ``{docId}#c{NNNN}`` 与 chunk 文本（**不是**用检索结果反推，避免循环论证）；
    2. 若服务端 sqlite 已存在 ``doc_eval_*`` 记录，额外做一次「离线复算 vs 真实入库」
       chunkId 一致性交叉校验并打印（不参与生成，纯证据）；
    3. 从 chunk 文本的**子句**中抽取「问题主题短语 + 答案数值短语」，
       按模板批量生成题目；每条都自检 ``expected_chunk_ids ⊆ manifest`` 且
       ``expected_answer_keywords`` 是对应 chunk 文本的子串，不满足则丢弃（宁少不假）。

三类题目（``type``）：
    * ``normal``    —— 单 chunk 的显式事实（制度条文）
    * ``table``     —— 表格行：表头 + 行值
    * ``cross_doc`` —— 同一主题在两篇文档各含依据，``expected_doc_ids`` 长度 2

用法::

    python eval/make_dataset.py
    python eval/make_dataset.py --normal 120 --table 40 --cross 40
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402  - 同目录模块，需先注入 sys.path

# ---------------------------------------------------------------------------
# 生成配额（略高于 PRD 下限，留出被自检丢弃的余量）
# ---------------------------------------------------------------------------
TARGET_NORMAL = 130
TARGET_TABLE = 45
TARGET_CROSS = 40

#: 强数值短语：数字（中文/阿拉伯）+ 明确计量单位（长单位在前，避免被短单位截断）
_STRONG_VALUE_RE = re.compile(
    r"(?:百分之[零一二三四五六七八九十百千]+"
    r"|[0-9]+(?:\.[0-9]+)?"
    r"|[零一二三四五六七八九十百千万两]+)"
    r"(?:个工作日|工作日|小时|分钟|个月|元|天|日|次|年|倍|%)"
)

#: 弱数值短语：只有量词「个 / 位 / 级」时单独一档，优先级低于强数值
_WEAK_VALUE_RE = re.compile(
    r"(?:[0-9]+|[零一二三四五六七八九十百千万两]+)(?:个|位|级)"
)

#: 兼容旧名（对外只暴露 ``extract_value``）
_VALUE_RE = _STRONG_VALUE_RE

#: 子句切分：只在句末标点（。；！？）与换行处切，保留完整语义词组
_CLAUSE_SPLIT_RE = re.compile(r"[。；！？\n]")

#: 主题短语切分：逗号/顿号/冒号，用于取「第一个完整语段」作为问题主题
_PHRASE_SPLIT_RE = re.compile(r"[，、：,;]")

#: 归一化用于去重
_WS_RE = re.compile(r"\s+")

# 题目模板（``{topic}`` 会被替换为主题短语）
NORMAL_TEMPLATES: Tuple[str, ...] = (
    "制度中「{topic}」是怎么规定的？",
    "关于「{topic}」，公司有哪些具体要求？",
    "请说明「{topic}」的执行标准。",
    "「{topic}」有没有上限或者限制条件？",
    "员工手册对「{topic}」是怎么写的？",
    "「{topic}」适用于哪些情形？",
)

TABLE_TEMPLATES: Tuple[str, ...] = (
    "查表：当{header1}是「{value1}」时，{header2}和{header3}分别是什么？",
    "「{value1}」对应的{header2}与{header3}是多少？",
    "在制度表格中，{header1}为「{value1}」的这一行有哪些内容？",
    "如果{header1}是「{value1}」，那么{header2}怎么规定？",
    "{header1}为「{value1}」的记录里，{header3}填的是什么？",
)

CROSS_TEMPLATES: Tuple[str, ...] = (
    "关于{topic}，IT 运维管理规范与安全生产管理规定分别有哪些要求？",
    "{topic}在运维侧和安全生产侧的要求有什么不同？",
    "《IT 运维管理规范》和《安全生产管理规定》对{topic}分别是怎样规定的？",
    "{topic}需要同时满足运维与安全两方面的哪些要求？",
    "同时查阅两份制度：{topic}的具体要求包括哪些？",
)


# ---------------------------------------------------------------------------
# 文本工具
# ---------------------------------------------------------------------------
def normalize(text: str) -> str:
    """压缩空白，用于问题去重与短语比较。"""
    return _WS_RE.sub("", text or "")


def extract_value(clause: str) -> Optional[str]:
    """从句子里抽第一个「数字 + 单位」短语（强单位优先，其次弱单位）。"""
    for pattern in (_STRONG_VALUE_RE, _WEAK_VALUE_RE):
        match = pattern.search(clause or "")
        if match:
            value = match.group(0).strip()
            if value:
                return value
    return None


def all_values(text: str, limit: int = 0) -> List[str]:
    """按「长度优先」抽取文本中的强数值短语（去重，可选截断）。

    长短语优先可避免 PDF 换行把「三十天」切成「十天」时取到更弱的证据。
    """
    seen: List[str] = []
    for match in _STRONG_VALUE_RE.finditer(text or ""):
        value = match.group(0).strip()
        if value and value not in seen:
            seen.append(value)
    seen.sort(key=lambda item: (-len(item), item))
    return seen[:limit] if limit else seen


def chunk_segments(text: str) -> List[str]:
    """把 chunk 文本按换行切成段（保证后续短语一定是 chunk 文本的连续子串）。"""
    return [segment.strip() for segment in (text or "").split("\n") if segment.strip()]


def clause_units(text: str, min_len: int = 12) -> List[Tuple[str, List[str]]]:
    """把 chunk 文本切成 ``[(主题短语, [答案关键词...]), ...]``。

    主题短语取句子前 24 字符（不跨行），答案关键词优先取数值型短语（``六百元`` /
    ``十五个工作日`` / ``百分之三百``），取不到时退化为句子尾部的连续片段。
    二者均为 chunk 文本的**连续子串**；若关键词与主题完全相同则丢弃该单元（避免同义反复）。
    """
    units: List[Tuple[str, List[str]]] = []
    seen: set[str] = set()
    for segment in chunk_segments(text):
        for raw_clause in _CLAUSE_SPLIT_RE.split(segment):
            clause = raw_clause.strip()
            if len(clause) < min_len:
                continue
            # 主题取「第一个逗号/顿号/冒号之前的完整语段」，避免把句子从中间截断
            fragments = [item.strip() for item in _PHRASE_SPLIT_RE.split(clause) if item.strip()]
            topic = fragments[0] if fragments else clause
            if len(topic) < min_len and len(fragments) > 1:
                topic = "，".join(fragments[:2])
            topic = (topic if len(topic) <= 30 else topic[:30]).rstrip("，、：；,.:; ")
            if len(topic) < min_len or normalize(topic) in seen:
                continue
            keywords: List[str] = []
            value = extract_value(clause)
            if value and value in text and normalize(value) != normalize(topic):
                keywords.append(value)
            if len(clause) >= 18:
                tail = clause[-12:].lstrip("，、：；,.:; ")
                if tail in text and normalize(tail) != normalize(topic) and tail not in keywords:
                    keywords.append(tail)
            if not keywords:
                continue
            seen.add(normalize(topic))
            units.append((topic, keywords))
    return units


# ---------------------------------------------------------------------------
# 各类题目的构造
# ---------------------------------------------------------------------------
def build_normal_questions(
    chunks: Sequence[Dict[str, Any]],
    target: int,
    start_index: int,
    max_templates_per_unit: int = 3,
) -> List[Dict[str, Any]]:
    """``normal`` 题：按「单元 × 模板」展开，并轮转覆盖全部段落。

    跳过纯标题块（文本 < 60 字符），避免出现「制度中「<文档标题>」是怎么规定的」这类退化题。
    """
    entries: List[Tuple[Dict[str, Any], str, List[str], int]] = []
    for chunk in chunks:
        if len(chunk["text"].strip()) < 60:
            continue
        for unit_index, (topic, keywords) in enumerate(clause_units(chunk["text"])):
            entries.append((chunk, topic, keywords, unit_index))
    if not entries:
        return []

    rows: List[Dict[str, Any]] = []
    used_questions: set[str] = set()
    for template_round in range(max_templates_per_unit):
        for chunk, topic, keywords, unit_index in entries:
            if len(rows) >= target:
                return rows
            template = NORMAL_TEMPLATES[(unit_index + template_round) % len(NORMAL_TEMPLATES)]
            question = template.format(topic=topic)
            if question in used_questions:
                continue
            if not all(keyword in chunk["text"] for keyword in keywords):
                continue
            used_questions.add(question)
            rows.append(
                _make_row(
                    index=start_index + len(rows) + 1,
                    qtype="normal",
                    question=question,
                    doc_ids=[chunk["docId"]],
                    chunk_ids=[chunk["chunkId"]],
                    keywords=keywords,
                    notes="句子主题 + 数值短语；主题取自 chunk 原文连续子串",
                )
            )
    return rows


def build_table_questions(
    chunks: Sequence[Dict[str, Any]],
    target: int,
    start_index: int,
) -> List[Dict[str, Any]]:
    """``table`` 题：只取「表格行块」（``locator.table/row`` 非空），表头 + 行值成题。"""
    rows: List[Dict[str, Any]] = []
    used_questions: set[str] = set()
    row_chunks = [chunk for chunk in chunks if chunk.get("table") and chunk.get("row")]
    template_counter = 0
    for chunk in row_chunks:
        lines = chunk_segments(chunk["text"])
        if len(lines) < 2:
            continue
        header = [cell.strip() for cell in lines[0].split("|")]
        values = [cell.strip() for cell in lines[1].split("|")]
        if len(header) < 3 or len(values) < 3:
            continue
        header1, header2, header3 = header[0], header[1], header[2]
        value1, value2, value3 = values[0], values[1], values[2]
        keywords = [item for item in (value2, value3) if item and item in chunk["text"]]
        if not keywords:
            continue
        for template in TABLE_TEMPLATES:
            if len(rows) >= target:
                break
            question = template.format(
                header1=header1, header2=header2, header3=header3, value1=value1
            )
            if question in used_questions:
                continue
            used_questions.add(question)
            template_counter += 1
            rows.append(
                _make_row(
                    index=start_index + len(rows) + 1,
                    qtype="table",
                    question=question,
                    doc_ids=[chunk["docId"]],
                    chunk_ids=[chunk["chunkId"]],
                    keywords=keywords,
                    notes=f"表格行题：table={chunk['table']} row={chunk['row']} col={chunk['col']}",
                )
            )
    return rows


def build_cross_questions(
    chunks_by_doc: Dict[str, List[Dict[str, Any]]],
    topics: Sequence[str],
    target: int,
    start_index: int,
) -> List[Dict[str, Any]]:
    """``cross_doc`` 题：同一主题在两篇文档各取一个 chunk，``expected_doc_ids`` 长度 2。"""
    chunks_a = chunks_by_doc.get(common.DOC_CROSS_A) or []
    chunks_b = chunks_by_doc.get(common.DOC_CROSS_B) or []
    rows: List[Dict[str, Any]] = []
    used_questions: set[str] = set()
    for topic in topics:
        chunk_a = _find_chunk(chunks_a, topic)
        chunk_b = _find_chunk(chunks_b, topic)
        if chunk_a is None or chunk_b is None:
            continue
        keywords: List[str] = []
        for chunk in (chunk_a, chunk_b):
            for value in all_values(chunk["text"], limit=2):
                if value not in keywords:
                    keywords.append(value)
        keywords = keywords[:4]
        if len(keywords) < 2:
            # 兜底：主题词本身在两篇 chunk 中都存在，作为最小可验证证据
            keywords = [topic] + [item for item in keywords if item != topic]
        for template in CROSS_TEMPLATES:
            if len(rows) >= target:
                break
            question = template.format(topic=topic)
            if question in used_questions:
                continue
            used_questions.add(question)
            rows.append(
                _make_row(
                    index=start_index + len(rows) + 1,
                    qtype="cross_doc",
                    question=question,
                    doc_ids=[chunk_a["docId"], chunk_b["docId"]],
                    chunk_ids=[chunk_a["chunkId"], chunk_b["chunkId"]],
                    keywords=keywords,
                    notes=f"跨文档题：主题「{topic}」在两篇文档各有依据",
                )
            )
    return rows


def _find_chunk(chunks: Sequence[Dict[str, Any]], topic: str) -> Optional[Dict[str, Any]]:
    """在给定文档的 chunk 里找第一个包含主题词的块。"""
    for chunk in chunks:
        if topic in (chunk.get("text") or ""):
            return chunk
    return None


def _make_row(
    index: int,
    qtype: str,
    question: str,
    doc_ids: Sequence[str],
    chunk_ids: Sequence[str],
    keywords: Sequence[str],
    notes: str,
) -> Dict[str, Any]:
    """按 dataset.jsonl 字段规范组装一条记录。"""
    return {
        "id": f"q{index:03d}",
        "type": qtype,
        "question": question,
        "expected_doc_ids": list(doc_ids),
        "expected_chunk_ids": list(chunk_ids),
        "expected_answer_keywords": list(keywords),
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------
def self_check(rows: Iterable[Dict[str, Any]], chunks_by_doc: Dict[str, List[Dict[str, Any]]]) -> int:
    """逐条自检：chunkId 存在于 manifest、关键词是对应 chunk 文本子串。

    Returns:
        被丢弃的条数（0 表示全部通过）。
    """
    valid_chunk_ids = {
        item["chunkId"] for items in chunks_by_doc.values() for item in items
    }
    text_by_chunk = {
        item["chunkId"]: item["text"] for items in chunks_by_doc.values() for item in items
    }
    dropped = 0
    for row in rows:
        chunk_ids = row.get("expected_chunk_ids") or []
        keywords = row.get("expected_answer_keywords") or []
        ok = bool(chunk_ids) and all(cid in valid_chunk_ids for cid in chunk_ids)
        if ok:
            combined = "".join(text_by_chunk[cid] for cid in chunk_ids)
            ok = bool(keywords) and all(keyword in combined for keyword in keywords)
        if not ok:
            dropped += 1
    return dropped


def main(argv: Sequence[str] | None = None) -> int:
    """生成 ``corpus_manifest.json`` + ``dataset.jsonl``。"""
    parser = argparse.ArgumentParser(description="生成评测标注集 eval/dataset.jsonl")
    parser.add_argument("--corpus-dir", default=str(common.CORPUS_DIR), help="语料目录")
    parser.add_argument("--dataset", default=str(common.DATASET_PATH), help="输出 dataset.jsonl")
    parser.add_argument("--manifest", default=str(common.MANIFEST_PATH), help="输出 corpus_manifest.json")
    parser.add_argument("--normal", type=int, default=TARGET_NORMAL, help="normal 题目标数")
    parser.add_argument("--table", type=int, default=TARGET_TABLE, help="table 题目标数")
    parser.add_argument("--cross", type=int, default=TARGET_CROSS, help="cross_doc 题目标数")
    args = parser.parse_args(argv)

    try:
        chunks_by_doc = common.offline_chunks(Path(args.corpus_dir))
    except FileNotFoundError as exc:
        common.fail(str(exc), 2)
        return 2

    # 0) 与真实入库交叉校验（若 sqlite 已有 doc_eval_* 记录）
    real = common.sqlite_chunk_ids()
    if real:
        mismatched = []
        for doc_id, items in chunks_by_doc.items():
            offline_ids = [item["chunkId"] for item in items]
            if doc_id in real and real[doc_id] != offline_ids:
                mismatched.append(doc_id)
        if mismatched:
            common.warn(f"离线复算与 sqlite 入库 chunkId 不一致: {mismatched}")
        else:
            common.info(f"交叉校验通过：{len(real)} 篇 doc_eval_* 的 chunkId 与 sqlite 完全一致")
    else:
        common.info("sqlite 中暂无 doc_eval_* 记录（服务未入库），仅用离线复算结果生成标注")

    # 1) manifest
    manifest = common.build_manifest(chunks_by_doc)
    common.write_json(Path(args.manifest), manifest)
    common.info(f"写出 {args.manifest}: {manifest['totalChunks']} chunks / {len(manifest['docIds'])} docs")

    # 2) 三类题目
    policy_chunks = chunks_by_doc.get(common.DOC_POLICY) or []
    table_chunks = chunks_by_doc.get(common.DOC_TABLE) or []
    topics = [topic for topic, _a, _b in _cross_topics()]

    normal_rows = build_normal_questions(policy_chunks, args.normal, 0)
    table_rows = build_table_questions(table_chunks, args.table, len(normal_rows))
    cross_rows = build_cross_questions(
        chunks_by_doc, topics, args.cross, len(normal_rows) + len(table_rows)
    )

    rows = normal_rows + table_rows + cross_rows
    dropped = self_check(rows, chunks_by_doc)
    if dropped:
        # 自检不过的条目直接丢弃（宁少不假），并重新编号保证 id 连续
        rows = [row for row in rows if self_check([row], chunks_by_doc) == 0]
        for position, row in enumerate(rows, start=1):
            row["id"] = f"q{position:03d}"
        common.warn(f"自检丢弃 {dropped} 条不满足「chunkId 存在 + 关键词为 chunk 子串」的题目")

    written = common.write_jsonl(Path(args.dataset), rows)
    counts = {name: 0 for name in common.TYPE_ORDER}
    for row in rows:
        counts[row["type"]] = counts.get(row["type"], 0) + 1

    common.info(f"写出 {args.dataset}: 共 {written} 条")
    common.info(f"分布: {common.fmt_distribution(counts)}")
    adequate = (
        written >= common.SAMPLE_SIZE_MIN
        and all(counts.get(name, 0) >= minimum for name, minimum in common.TYPE_MIN.items())
    )
    common.info(f"sampleSizeAdequate = {str(adequate).lower()}")
    if not adequate:
        common.warn("条数/分布未达 PRD D4-01 下限（N>=200, normal>=120, table>=40, cross_doc>=40）")
    return 0


def _cross_topics() -> Tuple[Tuple[str, str, str], ...]:
    """从 ``make_corpus`` 读取跨文档主题表（单一数据源，避免两处维护）。"""
    import make_corpus  # noqa: PLC0415 - 同目录模块

    return make_corpus.CROSS_TOPICS


if __name__ == "__main__":
    raise SystemExit(main())
