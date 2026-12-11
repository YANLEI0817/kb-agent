"""校验 ``eval/dataset.jsonl``（PRD D4-01 / E15 / E16，DESIGN_INCREMENT §7.5）。

校验项：
    1. 文件存在且可解析（缺失/解析失败 → **退出码 2**，E15）；
    2. 必填字段齐全、类型正确、``type`` ∈ {normal, table, cross_doc}（缺失/格式错 → **退出码 2**）；
    3. ``id`` 唯一且形如 ``q001``、``question`` 去重后唯一、``expected_chunk_ids`` 形如
       ``doc_xxx#cNNNN``、``cross_doc`` 题 ``expected_doc_ids`` ≥ 2；
    4. 条数 / 三类分布：不足 PRD 下限时**照常通过**但标注 ``sampleSizeAdequate=false``（E16）；
    5. 对 ``expected_chunk_ids`` 抽样（≥20 条）调用 I4
       ``GET /internal/docs/{docId}/chunks/{chunkId}`` 验证真实存在。

退出码：``0`` 通过；``2`` 输入缺陷（不写任何报告）；``3`` 显式 ``--require-remote`` 但服务不可达。

用法::

    python eval/validate_dataset.py
    python eval/validate_dataset.py --sample 30
    python eval/validate_dataset.py --skip-remote          # 不连服务（纯静态校验）
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402  - 同目录模块，需先注入 sys.path

REQUIRED_FIELDS = (
    "id",
    "type",
    "question",
    "expected_doc_ids",
    "expected_chunk_ids",
    "expected_answer_keywords",
)
ID_RE = re.compile(r"^q\d{3,}$")
DEFAULT_REMOTE_SAMPLE = 24


def _is_str_list(value: Any) -> bool:
    """是否为非空、元素均为非空字符串的 list。"""
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(isinstance(item, str) and item.strip() for item in value)
    )


def validate_rows(rows: Sequence[Dict[str, Any]]) -> List[str]:
    """静态校验全部记录，返回错误消息列表（空表示通过）。"""
    errors: List[str] = []
    seen_ids: Dict[str, int] = {}
    seen_questions: Dict[str, int] = {}

    for row in rows:
        lineno = row.get("__lineno__", 0)
        prefix = f"第 {lineno} 行"
        row_id = row.get("id") or f"<无 id>"
        prefix = f"{prefix}({row_id})"

        missing = [field for field in REQUIRED_FIELDS if field not in row]
        if missing:
            errors.append(f"{prefix} 缺少必填字段: {', '.join(missing)}")
            continue

        if not isinstance(row["id"], str) or not ID_RE.match(row["id"]):
            errors.append(f"{prefix} id 格式非法（应形如 q001）: {row['id']!r}")
        elif row["id"] in seen_ids:
            errors.append(f"{prefix} id 重复（首次出现于第 {seen_ids[row['id']]} 行）")
        else:
            seen_ids[row["id"]] = lineno

        if row["type"] not in common.TYPE_ORDER:
            errors.append(
                f"{prefix} type 取值非法: {row['type']!r}（应为 {list(common.TYPE_ORDER)}）"
            )

        question = row["question"]
        if not isinstance(question, str) or not question.strip():
            errors.append(f"{prefix} question 为空或非字符串")
        else:
            key = common_text_key(question)
            if key in seen_questions:
                errors.append(f"{prefix} question 重复（首次出现于第 {seen_questions[key]} 行）")
            else:
                seen_questions[key] = lineno

        if not _is_str_list(row["expected_doc_ids"]):
            errors.append(f"{prefix} expected_doc_ids 必须是非空字符串数组")
        if not _is_str_list(row["expected_chunk_ids"]):
            errors.append(f"{prefix} expected_chunk_ids 必须是非空字符串数组")
        else:
            bad = [item for item in row["expected_chunk_ids"] if not common.CHUNK_ID_RE.match(item)]
            if bad:
                errors.append(f"{prefix} expected_chunk_ids 格式非法: {bad}")
        if not _is_str_list(row["expected_answer_keywords"]):
            errors.append(f"{prefix} expected_answer_keywords 必须是非空字符串数组")

        if row.get("type") == "cross_doc":
            doc_ids = row.get("expected_doc_ids")
            if isinstance(doc_ids, list) and len(doc_ids) < 2:
                errors.append(f"{prefix} cross_doc 题 expected_doc_ids 必须 ≥ 2")

        if "top_k" in row and row["top_k"] is not None:
            if not isinstance(row["top_k"], int) or row["top_k"] <= 0:
                errors.append(f"{prefix} top_k 必须是正整数: {row['top_k']!r}")
        if "notes" in row and row["notes"] is not None and not isinstance(row["notes"], str):
            errors.append(f"{prefix} notes 必须是字符串")

    return errors


def common_text_key(text: str) -> str:
    """问题去重用的归一化键（去空白）。"""
    return re.sub(r"\s+", "", text or "")


def pick_remote_samples(
    rows: Sequence[Dict[str, Any]], sample_size: int
) -> List[Tuple[str, str]]:
    """按类别轮转抽取 ``(docId, chunkId)`` 样本，保证三类都被覆盖。"""
    buckets: Dict[str, List[Tuple[str, str]]] = {name: [] for name in common.TYPE_ORDER}
    for row in rows:
        doc_ids = row.get("expected_doc_ids") or []
        chunk_ids = row.get("expected_chunk_ids") or []
        if not doc_ids or not chunk_ids:
            continue
        bucket = buckets.setdefault(str(row.get("type")), [])
        for position, chunk_id in enumerate(chunk_ids):
            doc_id = str(chunk_id).split("#", 1)[0]
            if doc_id not in doc_ids:
                doc_id = str(doc_ids[min(position, len(doc_ids) - 1)])
            bucket.append((doc_id, str(chunk_id)))

    samples: List[Tuple[str, str]] = []
    taken: set[Tuple[str, str]] = set()
    cursor = {name: 0 for name in buckets}
    while len(samples) < sample_size:
        progressed = False
        for name in list(buckets):
            items = buckets[name]
            position = cursor.get(name, 0)
            # 跳过重复的 (docId, chunkId)，让抽样覆盖尽可能多的不同 chunk
            while position < len(items) and items[position] in taken:
                position += 1
            cursor[name] = position
            if position < len(items) and len(samples) < sample_size:
                samples.append(items[position])
                taken.add(items[position])
                cursor[name] = position + 1
                progressed = True
        if not progressed:
            break
    return samples


def _ingest_corpus(client: Any, corpus_dir: Path) -> Dict[str, Any]:
    """把语料灌入 ``/internal/ingest``（幂等），供 I4 抽样验证前置。"""
    from run_eval import ingest_corpus  # noqa: PLC0415 - 复用同一入库实现，避免两处漂移

    return ingest_corpus(client, corpus_dir, verbose=False)


def verify_remote(
    client: Any, samples: Sequence[Tuple[str, str]]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """调用 I4 逐条验证 chunkId 真实存在，返回 (明细, 错误列表)。"""
    details: List[Dict[str, Any]] = []
    errors: List[str] = []
    for doc_id, chunk_id in samples:
        path = f"/internal/docs/{quote(doc_id, safe='')}/chunks/{quote(chunk_id, safe='')}"
        try:
            response = client.get(path)
        except Exception as exc:
            errors.append(f"{chunk_id} 请求失败: {exc}")
            details.append({"chunkId": chunk_id, "ok": False, "reason": "request_failed"})
            continue
        if response.status_code != 200:
            errors.append(f"{chunk_id} 返回 {response.status_code}（应 200，说明 chunk 不存在）")
            details.append({"chunkId": chunk_id, "ok": False, "reason": f"status_{response.status_code}"})
            continue
        data = (response.json() or {}).get("data") or {}
        ok = str(data.get("chunkId") or "") == chunk_id
        details.append({"chunkId": chunk_id, "ok": ok, "docId": data.get("docId")})
        if not ok:
            errors.append(f"{chunk_id} 返回的 chunkId 不匹配: {data.get('chunkId')!r}")
    return details, errors


def main(argv: Sequence[str] | None = None) -> int:
    """校验入口；返回进程退出码。"""
    parser = argparse.ArgumentParser(description="校验 eval/dataset.jsonl")
    parser.add_argument("--dataset", default=str(common.DATASET_PATH), help="dataset.jsonl 路径")
    parser.add_argument("--sample", type=int, default=DEFAULT_REMOTE_SAMPLE,
                        help=f"I4 抽样条数（默认 {DEFAULT_REMOTE_SAMPLE}，下限 20）")
    parser.add_argument("--skip-remote", action="store_true", help="跳过 I4 抽样验证")
    parser.add_argument("--no-ingest", action="store_true",
                        help="跳过语料入库（语料已入库时使用；默认会先入库再抽样，保证 I4 可验证）")
    parser.add_argument("--require-remote", action="store_true",
                        help="服务不可达时以退出码 3 失败（默认降级为 WARN）")
    parser.add_argument("--report", default=str(common.REPORTS_DIR / "validate_dataset.json"),
                        help="通过时写出的校验报告路径")
    common.add_common_args(parser)
    args = parser.parse_args(argv)

    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        common.fail(f"数据集不存在: {dataset_path}", 2)
        return 2
    try:
        rows = common.read_jsonl(dataset_path)
    except ValueError as exc:
        common.fail(str(exc), 2)
        return 2
    if not rows:
        common.fail(f"数据集为空: {dataset_path}", 2)
        return 2

    # 1) 静态校验
    errors = validate_rows(rows)
    if errors:
        for message in errors:
            print(f"[FAIL] {message}", file=sys.stderr)
        common.fail(f"静态校验未通过，共 {len(errors)} 处问题（不生成任何报告）", 2)
        return 2

    counts = {name: 0 for name in common.TYPE_ORDER}
    for row in rows:
        counts[row["type"]] = counts.get(row["type"], 0) + 1
    adequate = (
        len(rows) >= common.SAMPLE_SIZE_MIN
        and all(counts.get(name, 0) >= minimum for name, minimum in common.TYPE_MIN.items())
    )

    common.info(f"静态校验通过：{len(rows)} 条")
    common.info(f"分布: {common.fmt_distribution(counts)}")
    common.info(f"sampleSizeAdequate = {str(adequate).lower()}")
    if not adequate:
        common.warn(
            "条数/分布不足 PRD 下限（N>=200, normal>=120, table>=40, cross_doc>=40），"
            "按 E16 放行并在报告中标注"
        )

    # 2) I4 抽样验证
    sample_size = max(20, int(args.sample))
    samples = pick_remote_samples(rows, sample_size)
    remote_details: List[Dict[str, Any]] = []
    remote_verified = False
    remote_errors: List[str] = []
    if args.skip_remote:
        common.warn("--skip-remote：未做 I4 抽样验证（chunkId 存在性仅由 manifest 保证）")
    else:
        client = common.make_client(args.base_url, args.internal_token)
        try:
            health = common.ensure_service(client)
            common.info(
                f"服务探活 OK: mode={health.get('mode')} vectorCount={health.get('vectorCount')}"
            )
            # 抽样前先确保语料已入库，否则 I4 必然 404（chunkId 无法真实取回）
            if args.no_ingest:
                common.warn("--no-ingest：假定语料已入库，直接做 I4 抽样")
            else:
                try:
                    summary = _ingest_corpus(client, Path(args.corpus_dir))
                    common.info(
                        f"语料入库: {len(summary['docs'])} 篇 / {summary['chunks']} chunks"
                        f"（duplicate={summary['duplicate']}）"
                    )
                    if summary["errors"]:
                        common.warn(f"部分语料入库失败: {summary['errors']}")
                except FileNotFoundError as exc:
                    common.warn(f"{exc}（跳过入库，I4 抽样可能 404）")
            remote_details, remote_errors = verify_remote(client, samples)
            remote_verified = not remote_errors
        except common.ServiceUnavailable as exc:
            message = f"服务不可达，跳过 I4 抽样验证: {exc}"
            if args.require_remote:
                common.fail(message, 3)
                return 3
            common.warn(message + "（如需要硬校验请加 --require-remote）")
        finally:
            client.close()

    for item in remote_details:
        if not item.get("ok"):
            print(f"[FAIL] I4 校验失败: {item}", file=sys.stderr)
    if remote_errors and remote_verified is False and remote_details:
        common.fail(f"I4 抽样验证未通过（{len(remote_errors)} 处），chunkId 不可真实取回", 2)
        return 2

    # 3) 通过时写出校验报告
    payload = {
        "checkedAt": common.now_iso(),
        "datasetPath": str(dataset_path),
        "total": len(rows),
        "distribution": counts,
        "sampleSizeAdequate": adequate,
        "typeMinimum": dict(common.TYPE_MIN),
        "sampleSizeMinimum": common.SAMPLE_SIZE_MIN,
        "remoteVerified": remote_verified,
        "remoteSampleSize": len(remote_details),
        "remoteSampleDetails": remote_details,
        "errors": [],
    }
    common.write_json(Path(args.report), payload)
    common.info(f"写出 {args.report}")
    common.info("校验结论: PASS（退出码 0）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
