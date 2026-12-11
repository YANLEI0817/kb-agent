"""token 对比：RAG Top-3 上下文 vs「全文塞入上下文」基线（PRD D4-03）。

口径（**唯一，写入报告**）：

    baselineTokens(q) = estimate_tokens(该题 expected_doc_ids 对应语料的**全文**)
                        —— 即「把相关文档整篇塞进上下文」的朴素基线
    ragTokens(q)      = estimate_tokens("".join(Top-K 命中段落文本)) + estimate_tokens(answer_q)
                        —— answer_q 取 ``/internal/chat/stream`` 的 ``result.answer``
    dropRate(q)       = (baselineTokens - ragTokens) / baselineTokens     （保留 4 位小数）
    avgDropRate       = mean(dropRate)
    medianDropRate    = median(dropRate)

    estimate_tokens(text) = ceil(cjk + other/4)，cjk = 汉字数，other = 非汉字字符数。

同时给出 ``corpusBaselineTokens``（**全部语料**拼接的 token 数）作为全局参考值，
便于人工抽验「baselineTokens 与语料字符折算一致」。

用法::

    python eval/run_token_compare.py
    python eval/run_token_compare.py --sample 20
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402  - 同目录模块，需先注入 sys.path
import run_eval  # noqa: E402  - 复用入库与检索逻辑


def build_doc_texts(corpus_dir: Path) -> Dict[str, str]:
    """``docId -> 该文档全文``（由 chunk 文本顺序拼接，与服务端分块同源）。"""
    chunks_by_doc = common.offline_chunks(corpus_dir)
    return {
        doc_id: "".join(item["text"] for item in items)
        for doc_id, items in chunks_by_doc.items()
    }


def stratified_sample(rows: Sequence[Dict[str, Any]], sample_size: int) -> List[Dict[str, Any]]:
    """按类别轮转抽样，保证 normal / table / cross_doc 三类都被 token 对比覆盖。

    顺序确定（同类别内保持 dataset.jsonl 原顺序），因此可复跑。
    """
    buckets: Dict[str, List[Dict[str, Any]]] = {name: [] for name in common.TYPE_ORDER}
    for row in rows:
        buckets.setdefault(str(row.get("type")), []).append(row)
    picked: List[Dict[str, Any]] = []
    cursor = {name: 0 for name in buckets}
    while len(picked) < sample_size:
        progressed = False
        for name in common.TYPE_ORDER:
            items = buckets.get(name) or []
            position = cursor.get(name, 0)
            if position < len(items) and len(picked) < sample_size:
                picked.append(items[position])
                cursor[name] = position + 1
                progressed = True
        if not progressed:
            break
    return picked


def build_markdown(report: Dict[str, Any]) -> str:
    """渲染 ``token_compare.md``。"""
    meta = report["meta"]
    summary = report["summary"]
    lines: List[str] = []
    lines.append("# token 对比报告（RAG Top-3 vs 全文基线，增量 v1.1）")
    lines.append("")
    lines.append("## 1. 元信息")
    lines.append("")
    lines.append(f"- 样本量 = **{summary['sampleSize']}**"
                 f"（EVAL_TOKEN_SAMPLE_SIZE = {meta['tokenSampleSize']}，不足取实际值）")
    lines.append(f"- 语料来源 = {meta['corpusSource']}")
    lines.append(f"- RAG_MODE = {meta['ragMode']} ｜ Embedding = {meta['embedding']}")
    lines.append(f"- 运行时间戳 = {meta['generatedAt']}")
    lines.append(f"- 检索 TopK = {meta['topK']}")
    lines.append(f"- EVAL_DATASET_PATH = `{meta['datasetPath']}`")
    lines.append(f"- 语料总字符数 = **{meta['corpusChars']}**"
                 f"（chunk 数 = {meta['corpusChunks']}）")
    lines.append(f"- corpusBaselineTokens（全部语料拼接）= **{summary['corpusBaselineTokens']}**")
    lines.append("")
    lines.append("## 2. token 口径")
    lines.append("")
    lines.append("```")
    lines.append(common.TOKEN_POLICY)
    lines.append("baselineTokens(q) = estimate_tokens(该题 expected_doc_ids 对应语料全文)")
    lines.append("ragTokens(q)      = estimate_tokens(join(Top-K 命中段落)) + estimate_tokens(answer)")
    lines.append("dropRate(q)       = (baselineTokens - ragTokens) / baselineTokens")
    lines.append("```")
    lines.append("")
    lines.append("## 3. 汇总")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 样本量 | {summary['sampleSize']} |")
    lines.append(f"| avgBaselineTokens | {summary['avgBaselineTokens']:.2f} |")
    lines.append(f"| avgRagTokens | {summary['avgRagTokens']:.2f} |")
    lines.append(f"| **avgDropRate** | **{summary['avgDropRate']:.4f}** |")
    lines.append(f"| **medianDropRate** | **{summary['medianDropRate']:.4f}** |")
    lines.append(f"| minDropRate / maxDropRate | {summary['minDropRate']:.4f} / "
                 f"{summary['maxDropRate']:.4f} |")
    lines.append(f"| 出现负降幅（RAG 更费 token）的题数 | {summary['negativeDropCount']} |")
    lines.append("")
    lines.append("### 分类别降幅")
    lines.append("")
    lines.append("| 类别 | n | avgBaselineTokens | avgRagTokens | avgDropRate | 负降幅题数 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for name in common.TYPE_ORDER:
        item = summary["byType"][name]
        lines.append(
            f"| {name} | {item['n']} | {item['avgBaselineTokens']:.2f} | "
            f"{item['avgRagTokens']:.2f} | {item['avgDropRate']:.4f} | "
            f"{item['negativeDropCount']} |"
        )
    lines.append("")
    lines.append(
        "> 负降幅说明：当目标文档本身很短（如 ``table.pdf`` 全文仅 "
        "532 字符）时，「整篇塞入」的基线 token 本就很低，而 RAG 侧还要额外计入 "
        "MockLLM 回显引用段落的答案 token，于是 RAG 反而更费 token。"
        "这是**如实测得的结论**，不做任何裁剪或凑数。"
    )
    lines.append("")
    lines.append("## 4. 逐题明细（前 10 条，全量见 JSON）")
    lines.append("")
    lines.append("| id | type | baselineTokens | ragTokens | dropRate | 语料字符数 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for item in report["perQuestion"][:10]:
        lines.append(
            f"| {item['id']} | {item['type']} | {item['baselineTokens']} | "
            f"{item['ragTokens']} | {item['dropRate']:.4f} | {item['baselineChars']} |"
        )
    lines.append("")
    lines.append("## 5. baselineTokens 抽验说明")
    lines.append("")
    lines.append("`baselineChars` 为对应语料全文字符数，`baselineTokens` 由")
    lines.append("`ceil(cjk + other/4)` 折算；抽验方法：取任一题的 `baselineChars`，")
    lines.append("用 `python -c \"import eval.common as c; print(c.estimate_tokens(open(path).read()))\"`")
    lines.append("复算即得同一数值。")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """token 对比入口；返回进程退出码。"""
    parser = argparse.ArgumentParser(description="token 对比：RAG Top-3 vs 全文基线")
    parser.add_argument("--report-dir", default=str(common.REPORTS_DIR), help="报告输出目录")
    parser.add_argument("--sample", type=int, default=common.EVAL_TOKEN_SAMPLE_SIZE,
                        help=f"样本量（默认 {common.EVAL_TOKEN_SAMPLE_SIZE}，不足取实际值）")
    parser.add_argument("--no-ingest", action="store_true", help="跳过语料入库")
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

    sample_size = max(1, min(int(args.sample), len(rows)))
    rows = stratified_sample(rows, sample_size)

    corpus_dir = Path(args.corpus_dir)
    try:
        doc_texts = build_doc_texts(corpus_dir)
    except FileNotFoundError as exc:
        common.fail(str(exc), 2)
        return 2
    corpus_text = "".join(doc_texts.get(doc_id, "") for doc_id in sorted(doc_texts))
    corpus_chars = sum(len(text) for text in doc_texts.values())
    corpus_chunks = 0
    try:
        corpus_chunks = sum(len(items) for items in common.offline_chunks(corpus_dir).values())
    except FileNotFoundError:
        corpus_chunks = 0

    client = common.make_client(args.base_url, args.internal_token)
    try:
        health = common.ensure_service(client)
    except common.ServiceUnavailable as exc:
        client.close()
        common.fail(f"服务不可达: {exc}", 3)
        return 3

    try:
        if not args.no_ingest:
            summary = run_eval.ingest_corpus(client, corpus_dir, args.verbose)
            if summary["errors"]:
                common.warn(f"部分语料入库失败: {summary['errors']}")

        per_question: List[Dict[str, Any]] = []
        for row in rows:
            doc_ids = [str(item) for item in (row.get("expected_doc_ids") or [])]
            baseline_text = "".join(doc_texts.get(doc_id, "") for doc_id in doc_ids)
            stats = common.text_char_stats(baseline_text)
            baseline_tokens = stats["tokens"]

            record: Dict[str, Any] = {
                "id": row.get("id"),
                "type": row.get("type"),
                "question": row.get("question"),
                "expectedDocIds": doc_ids,
                "baselineChars": stats["chars"],
                "baselineCjk": stats["cjk"],
                "baselineOther": stats["other"],
                "baselineTokens": baseline_tokens,
                "hitChunkIds": [],
                "hitTokens": 0,
                "answerTokens": 0,
                "ragTokens": baseline_tokens,
                "dropRate": 0.0,
                "error": None,
            }
            try:
                hits = common.retrieve(client, str(row.get("question") or ""), args.top_k)
                hit_text = "".join(str(hit.get("text") or "") for hit in hits[: args.top_k])
                answer, _payload = common.chat_answer_with_payload(
                    client, str(row.get("question") or ""), args.top_k
                )
                record["hitChunkIds"] = [str(hit.get("chunkId") or "") for hit in hits[: args.top_k]]
                record["hitTokens"] = common.estimate_tokens(hit_text)
                record["answerTokens"] = common.estimate_tokens(answer)
                record["ragTokens"] = record["hitTokens"] + record["answerTokens"]
            except Exception as exc:
                record["error"] = f"{type(exc).__name__}: {exc}"
                common.warn(f"{record['id']} 取 token 失败: {exc}")
            if baseline_tokens > 0:
                record["dropRate"] = round(
                    (baseline_tokens - record["ragTokens"]) / baseline_tokens, 4
                )
            per_question.append(record)
            if args.verbose:
                common.info(
                    f"{record['id']} baseline={record['baselineTokens']} "
                    f"rag={record['ragTokens']} drop={record['dropRate']:.4f}"
                )
    finally:
        client.close()

    drops = [item["dropRate"] for item in per_question if item["error"] is None]
    by_type: Dict[str, Dict[str, Any]] = {}
    for name in common.TYPE_ORDER:
        subset = [item for item in per_question if item["type"] == name and item["error"] is None]
        values = [item["dropRate"] for item in subset]
        by_type[name] = {
            "n": len(subset),
            "avgBaselineTokens": round(
                sum(item["baselineTokens"] for item in subset) / len(subset), 2
            ) if subset else 0.0,
            "avgRagTokens": round(
                sum(item["ragTokens"] for item in subset) / len(subset), 2
            ) if subset else 0.0,
            "avgDropRate": round(sum(values) / len(values), 4) if values else 0.0,
            "negativeDropCount": sum(1 for value in values if value < 0),
        }
    summary = {
        "sampleSize": len(per_question),
        "errored": sum(1 for item in per_question if item["error"]),
        "corpusBaselineTokens": common.estimate_tokens(corpus_text),
        "avgBaselineTokens": round(
            sum(item["baselineTokens"] for item in per_question) / max(1, len(per_question)), 2
        ),
        "avgRagTokens": round(
            sum(item["ragTokens"] for item in per_question) / max(1, len(per_question)), 2
        ),
        "avgDropRate": round(sum(drops) / len(drops), 4) if drops else 0.0,
        "medianDropRate": round(statistics.median(drops), 4) if drops else 0.0,
        "minDropRate": round(min(drops), 4) if drops else 0.0,
        "maxDropRate": round(max(drops), 4) if drops else 0.0,
        "negativeDropCount": sum(1 for value in drops if value < 0),
        "byType": by_type,
    }

    report = {
        "meta": {
            "generatedAt": common.now_iso(),
            "datasetPath": str(dataset_path),
            "corpusDir": str(corpus_dir),
            "topK": args.top_k,
            "tokenSampleSize": common.EVAL_TOKEN_SAMPLE_SIZE,
            "corpusSource": "自建样例/合成语料（决策 F，非生产语料）",
            "ragMode": str(health.get("mode") or "unknown"),
            "embedding": str((health.get("adapters") or {}).get("embedding") or "unknown"),
            "corpusChars": corpus_chars,
            "corpusChunks": corpus_chunks,
            "tokenPolicy": common.TOKEN_POLICY,
        },
        "summary": summary,
        "perQuestion": per_question,
    }

    report_dir = Path(args.report_dir)
    common.write_json(report_dir / "token_compare.json", report)
    common.write_markdown(report_dir / "token_compare.md", build_markdown(report))

    common.info("===== token 对比 =====")
    common.info(f"样本量={summary['sampleSize']} errored={summary['errored']}")
    common.info(f"语料总字符数={corpus_chars} corpusBaselineTokens={summary['corpusBaselineTokens']}")
    common.info(
        f"avgBaselineTokens={summary['avgBaselineTokens']} avgRagTokens={summary['avgRagTokens']}"
    )
    common.info(
        f"avgDropRate={summary['avgDropRate']:.4f} medianDropRate={summary['medianDropRate']:.4f}"
    )
    common.info(f"写出 {report_dir / 'token_compare.json'} 与 token_compare.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
