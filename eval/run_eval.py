"""检索评测主脚本：入库语料 → 逐题检索 → 计算三指标 → 写报告（PRD D4-02/D4-04/D4-05）。

指标口径（**脚本计算，禁止手改**）：

    top3HitRate            = |{q : Top-K 命中 expected_chunk_ids 之一 **或** 命中 expected_doc_ids 之一}| / N
    top3ChunkHitRate       = |{q : Top-K 命中 expected_chunk_ids 之一}| / N           （补充：更严口径）
    citationAccuracy       = |{q : Top-K 任一引用文本包含 expected_answer_keywords 之一}| / N
    citationPrecisionMicro = Σ_q |hits_q ∩ expected_chunk_ids_q| / Σ_q |hits_q|         （DESIGN §7.3 micro 口径）
    crossDocHitRate        = |{q ∈ cross_doc : expected_doc_ids_q ⊆ docs(hits_q)}| / |cross_doc|

    * 分母 N 恒为全量题数（含 ``errored`` 题，计未命中，E17）；
    * 分母为 0 时该指标记 ``0.0`` 并计入 ``noHitsCount``；
    * ``K = --top-k``（默认 ``EVAL_TOP_K = 3``）。

退出码：``0`` 正常（指标不达标也算正常，如实报告）；``2`` 输入缺陷；``3`` 服务不可达。

用法::

    python eval/run_eval.py
    python eval/run_eval.py --limit 20 --verbose
    python eval/run_eval.py --no-ingest          # 语料已入库，跳过入库
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402  - 同目录模块，需先注入 sys.path

#: 未达标阈值（PRD 不设门禁，仅用于报告中的「未达标项列表」）
TOP3_TARGET = 0.88
CITATION_TARGET = 0.92
CROSS_DOC_TARGET = 0.92

LIMITATIONS: Tuple[str, ...] = (
    "语料为**自建样例/合成语料**（决策 F），非企业真实文档，结论不可外推到生产语料。",
    "``RAG_MODE=memory`` 使用 ``HashEmbedding(256)``（字符级 bi/tri-gram 哈希）与 "
    "``RuleReranker``，**不具备语义召回能力**；题目由语料句子模板化生成，"
    "存在字面重合偏置，命中率偏高不代表生产表现。",
    "评测只覆盖「检索是否命中标注段落」，不评价答案生成质量（LLM 为 MockLLM）。",
    "``expected_chunk_ids`` 由服务端同一条分块路径离线复算得到，"
    "若语料文件或 ``chunk_size/chunk_overlap`` 变更，需重新执行 make_dataset。",
    "单题异常按 E17 计为未命中并记录 ``error``，不中断整体评测。",
)


# ---------------------------------------------------------------------------
# 入库
# ---------------------------------------------------------------------------
def ingest_corpus(client: Any, corpus_dir: Path, verbose: bool = False) -> Dict[str, Any]:
    """把 ``eval/corpus/`` 下全部语料以固定 docId 灌入 ``/internal/ingest``。"""
    paths = common.corpus_paths(corpus_dir)
    if not paths:
        raise FileNotFoundError(f"语料目录为空: {corpus_dir}")
    summary: Dict[str, Any] = {"docs": [], "duplicate": 0, "chunks": 0, "errors": []}
    for doc_id, path in paths.items():
        try:
            data = common.ingest_file(client, doc_id, path)
        except Exception as exc:
            summary["errors"].append(f"{doc_id}: {exc}")
            common.warn(f"入库失败 {doc_id}: {exc}")
            continue
        chunk_count = int(data.get("chunkCount") or 0)
        duplicate = bool(data.get("duplicate"))
        summary["chunks"] += chunk_count
        summary["duplicate"] += 1 if duplicate else 0
        summary["docs"].append(
            {
                "docId": doc_id,
                "file": path.name,
                "chunkCount": chunk_count,
                "duplicate": duplicate,
                "parserInfo": data.get("parserInfo"),
            }
        )
        if verbose:
            common.info(
                f"入库 {doc_id} <- {path.name}: chunks={chunk_count} duplicate={duplicate}"
            )
    return summary


# ---------------------------------------------------------------------------
# 单题评测
# ---------------------------------------------------------------------------
def evaluate_one(
    client: Any,
    row: Dict[str, Any],
    top_k: int,
) -> Dict[str, Any]:
    """评测单题；任何异常都转成 ``errored`` 记录（E17）。"""
    expected_chunks: List[str] = list(row.get("expected_chunk_ids") or [])
    expected_docs: List[str] = list(row.get("expected_doc_ids") or [])
    keywords: List[str] = list(row.get("expected_answer_keywords") or [])
    expected_chunk_set = set(expected_chunks)
    expected_doc_set = set(expected_docs)

    record: Dict[str, Any] = {
        "id": row.get("id"),
        "type": row.get("type"),
        "question": row.get("question"),
        "expectedChunkIds": expected_chunks,
        "expectedDocIds": expected_docs,
        "expectedAnswerKeywords": keywords,
        "hits": [],
        "hitChunk": False,
        "hitDoc": False,
        "hit": False,
        "keywordsHit": False,
        "error": None,
        "reason": "",
    }
    try:
        hits = common.retrieve(client, str(row.get("question") or ""), top_k)
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
        record["reason"] = "error"
        return record

    hit_ids: List[str] = []
    doc_ids: Set[str] = set()
    for hit in hits[:top_k]:
        chunk_id = str(hit.get("chunkId") or "")
        doc_id = str(hit.get("docId") or "")
        text = str(hit.get("text") or "")
        hit_ids.append(chunk_id)
        if doc_id:
            doc_ids.add(doc_id)
        record["hits"].append(
            {
                "chunkId": chunk_id,
                "docId": doc_id,
                "score": hit.get("score"),
                "textPreview": text[:160],
                "textChars": len(text),
            }
        )

    record["hitChunk"] = bool(expected_chunk_set & set(hit_ids))
    record["hitDoc"] = bool(expected_doc_set & doc_ids)
    record["hit"] = record["hitChunk"] or record["hitDoc"]
    joined = "\n".join(str(hit.get("text") or "") for hit in hits[:top_k])
    record["keywordsHit"] = any(keyword in joined for keyword in keywords)

    if record["hitChunk"]:
        record["reason"] = "chunk_hit"
    elif record["hitDoc"]:
        record["reason"] = "doc_hit_chunk_miss"
    elif not hit_ids:
        record["reason"] = "no_hits"
    else:
        record["reason"] = "doc_miss"
    return record


# ---------------------------------------------------------------------------
# 指标汇总
# ---------------------------------------------------------------------------
def summarize(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """按上表口径计算全部指标。"""
    total = len(records)
    chunk_hits = sum(1 for item in records if item["hitChunk"])
    hits = sum(1 for item in records if item["hit"])
    keyword_hits = sum(1 for item in records if item["keywordsHit"])
    errored = sum(1 for item in records if item["error"])
    no_hits = sum(1 for item in records if not item["hits"])

    matched = 0
    retrieved = 0
    for item in records:
        hit_ids = {hit["chunkId"] for hit in item["hits"]}
        matched += len(hit_ids & set(item["expectedChunkIds"]))
        retrieved += len(hit_ids)

    cross = [item for item in records if item["type"] == "cross_doc"]
    cross_hits = 0
    for item in cross:
        docs = {hit["docId"] for hit in item["hits"]}
        if set(item["expectedDocIds"]) and set(item["expectedDocIds"]) <= docs:
            cross_hits += 1

    by_type: Dict[str, Dict[str, Any]] = {}
    for name in common.TYPE_ORDER:
        subset = [item for item in records if item["type"] == name]
        by_type[name] = {
            "n": len(subset),
            "hit": sum(1 for item in subset if item["hit"]),
            "hitChunk": sum(1 for item in subset if item["hitChunk"]),
            "top3HitRate": common.ratio(sum(1 for item in subset if item["hit"]), len(subset)),
            "top3ChunkHitRate": common.ratio(
                sum(1 for item in subset if item["hitChunk"]), len(subset)
            ),
        }

    return {
        "N": total,
        "top3HitRate": common.ratio(hits, total),
        "top3HitRateNumerator": hits,
        "top3ChunkHitRate": common.ratio(chunk_hits, total),
        "top3ChunkHitRateNumerator": chunk_hits,
        "citationAccuracy": common.ratio(keyword_hits, total),
        "citationAccuracyNumerator": keyword_hits,
        "citationPrecisionMicro": common.ratio(matched, retrieved),
        "citationPrecisionMicroNumerator": matched,
        "citationPrecisionMicroDenominator": retrieved,
        "crossDocHitRate": common.ratio(cross_hits, len(cross)),
        "crossDocHitRateNumerator": cross_hits,
        "crossDocDenominator": len(cross),
        "errored": errored,
        "noHitsCount": no_hits,
        "byType": by_type,
    }


def unmet_items(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成「未达标项列表」（仅用于如实披露，不改变退出码）。"""
    checks = (
        ("top3HitRate", TOP3_TARGET,
         "哈希向量无语义召回：memory 模式下 HashEmbedding(256) 只做字面 n-gram 匹配，"
         "同义改写与长句指代无法召回"),
        ("citationAccuracy", CITATION_TARGET,
         "引用准确率依赖命中段落是否包含标注关键词；命中但段落被切分/换行会漏判"),
        ("crossDocHitRate", CROSS_DOC_TARGET,
         "跨文档要求 Top-3 同时覆盖两篇文档；Top-3 只有 3 个槽位，"
         "另一篇的依据段落容易被同文档其它段落挤占"),
    )
    unmet: List[Dict[str, Any]] = []
    for name, target, reason in checks:
        value = float(metrics.get(name) or 0.0)
        if value < target:
            unmet.append(
                {
                    "metric": name,
                    "value": value,
                    "target": target,
                    "gap": round(target - value, 4),
                    "reason": reason,
                }
            )
    return unmet


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def build_markdown(report: Dict[str, Any]) -> str:
    """渲染 ``report.md``（含 6 项元信息 + 指标表 + 分类别 + 未达标 + 局限）。"""
    meta = report["meta"]
    metrics = report["metrics"]
    lines: List[str] = []
    lines.append("# 检索评测报告（增量 v1.1）")
    lines.append("")
    lines.append("## 1. 元信息")
    lines.append("")
    lines.append(f"- 样本量 N = **{meta['sampleSizeN']}**"
                 f"（sampleSizeAdequate = {str(meta['sampleSizeAdequate']).lower()}）")
    lines.append(f"- 语料来源 = {meta['corpusSource']}")
    lines.append(
        f"- RAG_MODE = {meta['ragMode']} ｜ Embedding = {meta['embedding']} ｜ "
        f"Reranker = {meta['reranker']}"
    )
    lines.append(f"- 运行时间戳 = {meta['generatedAt']}")
    lines.append(f"- 检索 TopK = {meta['topK']}")
    lines.append(f"- EVAL_DATASET_PATH = `{meta['datasetPath']}`")
    lines.append(f"- EVAL_CORPUS_DIR = `{meta['corpusDir']}`")
    lines.append(
        f"- 类别分布 = {common.fmt_distribution(meta['typeDistribution'])}"
        f"（下限 normal>=120 / table>=40 / cross_doc>=40）"
    )
    lines.append(f"- 语料总字符数 = {meta['corpusChars']}（chunk 数 = {meta['corpusChunks']}）")
    lines.append(f"- duplicateIngest = {metrics['duplicateIngest']}")
    lines.append("")
    lines.append("## 2. 指标（脚本计算值，禁止手改）")
    lines.append("")
    lines.append("| 指标 | 值 | 分子/分母 |")
    lines.append("| --- | --- | --- |")
    lines.append(
        f"| top3HitRate | {metrics['top3HitRate']:.4f} | "
        f"{metrics['top3HitRateNumerator']}/{metrics['N']} |"
    )
    lines.append(
        f"| top3ChunkHitRate（严口径，补充） | {metrics['top3ChunkHitRate']:.4f} | "
        f"{metrics['top3ChunkHitRateNumerator']}/{metrics['N']} |"
    )
    lines.append(
        f"| citationAccuracy | {metrics['citationAccuracy']:.4f} | "
        f"{metrics['citationAccuracyNumerator']}/{metrics['N']} |"
    )
    lines.append(
        f"| citationPrecisionMicro（DESIGN §7.3） | {metrics['citationPrecisionMicro']:.4f} | "
        f"{metrics['citationPrecisionMicroNumerator']}/"
        f"{metrics['citationPrecisionMicroDenominator']} |"
    )
    lines.append(
        f"| crossDocHitRate | {metrics['crossDocHitRate']:.4f} | "
        f"{metrics['crossDocHitRateNumerator']}/{metrics['crossDocDenominator']}"
        f"（分母=跨文档题数） |"
    )
    lines.append(
        f"| errored / noHitsCount | {metrics['errored']} / {metrics['noHitsCount']} | — |"
    )
    lines.append("")
    lines.append("## 3. 分类别 top3HitRate")
    lines.append("")
    lines.append("| 类别 | n | top3HitRate | top3ChunkHitRate |")
    lines.append("| --- | --- | --- | --- |")
    for name in common.TYPE_ORDER:
        item = metrics["byType"][name]
        lines.append(
            f"| {name} | {item['n']} | {item['top3HitRate']:.4f} | "
            f"{item['top3ChunkHitRate']:.4f} |"
        )
    lines.append("")
    lines.append("## 4. 未达标项列表")
    lines.append("")
    if report["unmet"]:
        lines.append("| 指标 | 实测 | 阈值 | 差距 | 归因 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in report["unmet"]:
            lines.append(
                f"| {item['metric']} | {item['value']:.4f} | {item['target']:.2f} | "
                f"{item['gap']:.4f} | {item['reason']} |"
            )
    else:
        lines.append("无（三指标均达到报告阈值，仅为自设参考阈值，非 PRD 门禁）。")
    lines.append("")
    lines.append("## 5. 局限声明")
    lines.append("")
    for index, item in enumerate(report["limitations"], start=1):
        lines.append(f"{index}. {item}")
    lines.append("")
    lines.append("## 6. 逐题明细")
    lines.append("")
    lines.append("完整逐题明细见 `report.json` 的 `perQuestion[]`；下表为前 10 条摘要。")
    lines.append("")
    lines.append("| id | type | 命中 | 原因 | Top-1 chunkId |")
    lines.append("| --- | --- | --- | --- | --- |")
    for item in report["perQuestion"][:10]:
        top1 = item["hits"][0]["chunkId"] if item["hits"] else "—"
        lines.append(
            f"| {item['id']} | {item['type']} | {'Y' if item['hit'] else 'N'} | "
            f"{item['reason']} | {top1} |"
        )
    lines.append("")
    lines.append("### 指标口径")
    lines.append("")
    lines.append("```")
    lines.append("top3HitRate            = |{q: Top-K ∩ expected_chunk_ids ≠ ∅ 或 Top-K.docId ∩ expected_doc_ids ≠ ∅}| / N")
    lines.append("top3ChunkHitRate       = |{q: Top-K ∩ expected_chunk_ids ≠ ∅}| / N")
    lines.append("citationAccuracy       = |{q: Top-K 任一 text 含 expected_answer_keywords 之一}| / N")
    lines.append("citationPrecisionMicro = Σ|hits ∩ expected_chunk_ids| / Σ|hits|")
    lines.append("crossDocHitRate        = |{q ∈ cross_doc: expected_doc_ids ⊆ docs(Top-K)}| / |cross_doc|")
    lines.append("分母为 0 → 记 0.0 并计入 noHitsCount；errored 题计入分母（未命中）")
    lines.append("```")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    """评测入口；返回进程退出码。"""
    parser = argparse.ArgumentParser(description="检索评测：三指标 + 报告")
    parser.add_argument("--report-dir", default=str(common.REPORTS_DIR), help="报告输出目录")
    parser.add_argument("--no-ingest", action="store_true", help="跳过语料入库（已入库时使用）")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0 = 全量，调试用）")
    common.add_common_args(parser)
    args = parser.parse_args(argv)

    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        common.fail(f"数据集不存在: {dataset_path}（先运行 python eval/make_dataset.py）", 2)
        return 2
    try:
        rows = common.read_jsonl(dataset_path)
    except ValueError as exc:
        common.fail(str(exc), 2)
        return 2
    if not rows:
        common.fail(f"数据集为空: {dataset_path}", 2)
        return 2
    if args.limit and args.limit > 0:
        rows = rows[: args.limit]

    counts = {name: 0 for name in common.TYPE_ORDER}
    for row in rows:
        counts[row["type"]] = counts.get(row["type"], 0) + 1
    adequate = (
        len(rows) >= common.SAMPLE_SIZE_MIN
        and all(counts.get(name, 0) >= minimum for name, minimum in common.TYPE_MIN.items())
    )

    client = common.make_client(args.base_url, args.internal_token)
    try:
        health = common.ensure_service(client)
    except common.ServiceUnavailable as exc:
        client.close()
        common.fail(f"服务不可达: {exc}", 3)
        return 3

    try:
        ingest_summary: Dict[str, Any] = {"docs": [], "duplicate": 0, "chunks": 0, "errors": []}
        if args.no_ingest:
            common.warn("--no-ingest：跳过语料入库，直接基于当前向量库评测")
        else:
            try:
                ingest_summary = ingest_corpus(client, Path(args.corpus_dir), args.verbose)
            except FileNotFoundError as exc:
                common.fail(str(exc), 2)
                return 2
            if ingest_summary["errors"]:
                common.warn(f"部分语料入库失败: {ingest_summary['errors']}")

        records: List[Dict[str, Any]] = []
        for row in rows:
            record = evaluate_one(client, row, args.top_k)
            records.append(record)
            if args.verbose:
                common.info(
                    f"{record['id']} [{record['type']}] hit={record['hit']} "
                    f"reason={record['reason']} top1="
                    f"{(record['hits'][0]['chunkId'] if record['hits'] else '—')}"
                )
    finally:
        client.close()

    metrics = summarize(records)
    metrics["duplicateIngest"] = ingest_summary["duplicate"]

    chunks_by_doc = {}
    try:
        chunks_by_doc = common.offline_chunks(Path(args.corpus_dir))
    except FileNotFoundError:
        common.warn("语料目录不可读，报告中语料字符数记 0")
    corpus_chars = sum(len(item["text"]) for items in chunks_by_doc.values() for item in items)
    corpus_chunks = sum(len(items) for items in chunks_by_doc.values())

    report = {
        "meta": {
            "generatedAt": common.now_iso(),
            "datasetPath": str(dataset_path),
            "corpusDir": str(Path(args.corpus_dir)),
            "topK": args.top_k,
            "sampleSizeN": len(rows),
            "sampleSizeAdequate": adequate,
            "typeDistribution": counts,
            "corpusSource": "自建样例/合成语料（决策 F，非生产语料）",
            "ragMode": str(health.get("mode") or "unknown"),
            "embedding": str((health.get("adapters") or {}).get("embedding") or "unknown"),
            "reranker": str((health.get("adapters") or {}).get("reranker") or "unknown"),
            "vectorCountBefore": health.get("vectorCount"),
            "corpusChars": corpus_chars,
            "corpusChunks": corpus_chunks,
            "ingest": ingest_summary,
        },
        "metrics": metrics,
        "unmet": unmet_items(metrics),
        "limitations": list(LIMITATIONS),
        "perQuestion": records,
    }

    report_dir = Path(args.report_dir)
    common.write_json(report_dir / "report.json", report)
    common.write_markdown(report_dir / "report.md", build_markdown(report))

    common.info("===== 评测结果 =====")
    common.info(f"N={metrics['N']}  sampleSizeAdequate={str(adequate).lower()}")
    common.info(
        f"top3HitRate={metrics['top3HitRate']:.4f} "
        f"({metrics['top3HitRateNumerator']}/{metrics['N']})"
    )
    common.info(
        f"top3ChunkHitRate={metrics['top3ChunkHitRate']:.4f} "
        f"({metrics['top3ChunkHitRateNumerator']}/{metrics['N']})"
    )
    common.info(
        f"citationAccuracy={metrics['citationAccuracy']:.4f} "
        f"({metrics['citationAccuracyNumerator']}/{metrics['N']})"
    )
    common.info(
        f"citationPrecisionMicro={metrics['citationPrecisionMicro']:.4f} "
        f"({metrics['citationPrecisionMicroNumerator']}/"
        f"{metrics['citationPrecisionMicroDenominator']})"
    )
    common.info(
        f"crossDocHitRate={metrics['crossDocHitRate']:.4f} "
        f"({metrics['crossDocHitRateNumerator']}/{metrics['crossDocDenominator']})"
    )
    common.info(f"errored={metrics['errored']} noHitsCount={metrics['noHitsCount']}")
    for name in common.TYPE_ORDER:
        item = metrics["byType"][name]
        common.info(f"  {name}: n={item['n']} top3HitRate={item['top3HitRate']:.4f}")
    if report["unmet"]:
        for item in report["unmet"]:
            common.warn(
                f"未达标 {item['metric']}={item['value']:.4f} < {item['target']:.2f}"
            )
    common.info(f"写出 {report_dir / 'report.json'} 与 report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
