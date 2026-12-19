"""评测体系验收（PRD D4-01..D4-05 / E15 / E16 / E17）—— 全部以**脚本真实退出码**判定。

隔离策略（关键）：
    评测会把 ``doc_eval_*`` 4 篇语料（49 chunk）灌入向量库，若打到共享 8001 会干扰
    ``test_documents`` 的 topK 断言与 zz 用例。因此本模块为评测单独拉起
    **8026 端口 + 独立 sqlite** 的 Agent 进程，脚本用 ``--base-url`` 指向它；
    报告全部写入临时目录，不覆盖 ``eval/reports/`` 下的既有产物。

诚实性核对（PRD D4-04 / IG8，本模块 T05 重点）：
    * 报告必须带样本量、语料来源（样例/合成）、RAG_MODE、时间戳、TopK、未达标项；
    * ``top3HitRate`` 必须同时给出严口径 ``top3ChunkHitRate``；
    * token 对比中 table 类的**负降幅**必须原样保留，不得隐藏；
    * ``baselineTokens`` 用本模块**独立实现**的 token 公式交叉复算。
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Sequence

from tests import iso_agent

ROOT = iso_agent.ROOT
EVAL_DIR = ROOT / "eval"
DATASET = EVAL_DIR / "dataset.jsonl"
CORPUS_DIR = EVAL_DIR / "corpus"
MANIFEST = EVAL_DIR / "corpus_manifest.json"

#: 独立端口（评测语料 doc_eval_* 只进这个进程的向量库）
PORT_EVAL = 8026

#: 报告必须包含的 6 项元信息（PRD D4-04）
REQUIRED_META_KEYS = ("sampleSizeN", "corpusSource", "ragMode", "generatedAt", "topK")


def estimate_tokens(text: str) -> int:
    """**本模块独立实现**的 token 口径：``ceil(cjk + other/4)``（PRD Q4）。

    故意不复用 ``eval/common.py``，以便对脚本数值做真正的交叉校验。
    """
    value = text or ""
    cjk = sum(1 for char in value if "\u4e00" <= char <= "\u9fff")
    other = len(value) - cjk
    return int(math.ceil(cjk + other / 4.0))


def read_dataset_rows() -> List[Dict[str, Any]]:
    """逐行读取 dataset.jsonl（跳过空行）。"""
    rows: List[Dict[str, Any]] = []
    for raw in DATASET.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line:
            rows.append(json.loads(line))
    return rows


class TestEvalPipeline(unittest.TestCase):
    """D4 评测：数据集校验 / 三指标报告 / 可复跑 / token 对比 / 诚实性。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.agent = iso_agent.IsolatedAgent(PORT_EVAL, name="eval").start()
        cls.workdir = Path(tempfile.mkdtemp(prefix="qa_eval_"))
        cls.dataset_rows = read_dataset_rows()
        cls.metrics_first: Dict[str, Any] | None = None

    @classmethod
    def tearDownClass(cls) -> None:
        cls.agent.stop()

    # ------------------------------------------------------------------ 内部工具
    def _run(self, script: str, args: Sequence[str], timeout: float = 900.0) -> subprocess.CompletedProcess:
        """执行 eval 脚本（剔除代理、UTF-8 输出），返回 CompletedProcess。"""
        command = [sys.executable, str(EVAL_DIR / script), *[str(item) for item in args]]
        return subprocess.run(
            command,
            cwd=str(ROOT),
            env=iso_agent.clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    def _run_eval(self, tag: str) -> Dict[str, Any]:
        """跑一次 run_eval，返回 report.json 内容。"""
        report_dir = self.workdir / f"reports_{tag}"
        proc = self._run(
            "run_eval.py",
            [
                "--base-url", self.agent.base_url,
                "--internal-token", iso_agent.INTERNAL_TOKEN,
                "--report-dir", report_dir,
            ],
        )
        self.assertEqual(proc.returncode, 0,
                         f"run_eval 退出码应为 0\nSTDOUT:\n{proc.stdout[-3000:]}\n"
                         f"STDERR:\n{proc.stderr[-3000:]}")
        report_path = report_dir / "report.json"
        self.assertTrue(report_path.exists(), f"未生成 {report_path}\nSTDOUT:\n{proc.stdout[-2000:]}")
        return json.loads(report_path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ T01 数据集校验
    def test_01_validate_dataset_exit_zero(self) -> None:
        """D4-01：``validate_dataset.py`` 退出码 0，条数/分布达标，I4 抽样真实可回取。"""
        report_path = self.workdir / "validate.json"
        proc = self._run(
            "validate_dataset.py",
            [
                "--base-url", self.agent.base_url,
                "--internal-token", iso_agent.INTERNAL_TOKEN,
                "--report", report_path,
                "--sample", "24",
            ],
        )
        self.assertEqual(proc.returncode, 0,
                         f"validate_dataset 退出码应为 0\nSTDOUT:\n{proc.stdout[-3000:]}\n"
                         f"STDERR:\n{proc.stderr[-3000:]}")
        self.assertTrue(report_path.exists(), "通过时必须写出校验报告")
        payload = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(payload.get("total"), len(self.dataset_rows), payload.get("total"))
        self.assertGreaterEqual(int(payload.get("total") or 0), 200, "样本量必须 >= 200")
        distribution = payload.get("distribution") or {}
        self.assertGreaterEqual(int(distribution.get("normal") or 0), 120, distribution)
        self.assertGreaterEqual(int(distribution.get("table") or 0), 40, distribution)
        self.assertGreaterEqual(int(distribution.get("cross_doc") or 0), 40, distribution)
        self.assertTrue(payload.get("sampleSizeAdequate"), payload.get("sampleSizeAdequate"))
        self.assertTrue(payload.get("remoteVerified"), "chunkId 必须经 I4 真实取回验证")
        self.assertGreaterEqual(int(payload.get("remoteSampleSize") or 0), 20, payload)
        details = payload.get("remoteSampleDetails") or []
        self.assertTrue(details and all(item.get("ok") for item in details),
                        f"I4 抽样应全部命中: {details[:3]}")
        print(f"[EVIDENCE][D4-01] exit=0 total={payload.get('total')} "
              f"distribution={iso_agent.dump(distribution)} "
              f"sampleSizeAdequate={payload.get('sampleSizeAdequate')} "
              f"remoteVerified={payload.get('remoteVerified')} "
              f"remoteSampleSize={payload.get('remoteSampleSize')}")

    # ------------------------------------------------------------------ T02 缺字段拒绝
    def test_02_missing_field_exit_2_without_report(self) -> None:
        """E15：删掉必填字段 -> 退出码 2，且**不生成**任何报告文件。"""
        raw_lines = DATASET.read_text(encoding="utf-8").splitlines()
        first = json.loads(raw_lines[0])
        first.pop("expected_answer_keywords", None)
        broken = self.workdir / "dataset_missing_field.jsonl"
        broken.write_text(
            "\n".join([json.dumps(first, ensure_ascii=False)] + raw_lines[1:]) + "\n",
            encoding="utf-8",
        )
        report_path = self.workdir / "must_not_exist.json"
        proc = self._run(
            "validate_dataset.py",
            ["--dataset", broken, "--report", report_path, "--skip-remote"],
        )
        self.assertEqual(proc.returncode, 2,
                         f"输入缺陷必须退出码 2\nSTDOUT:\n{proc.stdout[-2000:]}\n"
                         f"STDERR:\n{proc.stderr[-2000:]}")
        self.assertIn("expected_answer_keywords", proc.stderr,
                      f"stderr 应指出缺失字段: {proc.stderr[-800:]}")
        self.assertFalse(report_path.exists(), "输入缺陷时不得生成报告（E15）")
        print(f"[EVIDENCE][E15] exit={proc.returncode} reportExists={report_path.exists()} "
              f"stderrHead={proc.stderr.strip().splitlines()[0][:160] if proc.stderr.strip() else ''}")

    # ------------------------------------------------------------------ T03 三指标报告
    def test_03_run_eval_report_contains_metrics_and_meta(self) -> None:
        """D4-02/D4-04：报告含 N、三指标、6 项元信息 + 严口径 top3ChunkHitRate。"""
        report = self._run_eval("run1")
        meta = report.get("meta") or {}
        metrics = report.get("metrics") or {}

        self.assertEqual(int(meta.get("sampleSizeN") or 0), len(self.dataset_rows), meta)
        for key in REQUIRED_META_KEYS:
            self.assertIn(key, meta, f"报告元信息缺 {key}: {sorted(meta)}")
        self.assertIn("unmet", report, "报告必须给出未达标项列表（D4-04）")
        self.assertIsInstance(report.get("unmet"), list, report.get("unmet"))
        self.assertIn("自建样例/合成语料", str(meta.get("corpusSource")), meta)

        for key in ("top3HitRate", "top3ChunkHitRate", "citationAccuracy",
                    "crossDocHitRate", "citationPrecisionMicro"):
            self.assertIn(key, metrics, f"指标缺 {key}: {sorted(metrics)}")
            value = float(metrics[key])
            self.assertGreaterEqual(value, 0.0, metrics)
            self.assertLessEqual(value, 1.0, metrics)
        self.assertEqual(int(metrics.get("N") or 0), len(self.dataset_rows), metrics)
        self.assertEqual(int(metrics.get("errored") or 0), 0,
                         f"不应有检索异常题: {metrics.get('errored')}")
        self.assertEqual(len(report.get("perQuestion") or []), len(self.dataset_rows), metrics)

        markdown = (self.workdir / "reports_run1" / "report.md").read_text(encoding="utf-8")
        for token in ("样本量 N", "自建样例/合成语料", "RAG_MODE = memory",
                      "检索 TopK = 3", "top3ChunkHitRate", "未达标项列表"):
            self.assertIn(token, markdown, f"report.md 缺关键声明: {token}")

        type_distribution = meta.get("typeDistribution") or {}
        self.assertEqual(type_distribution.get("normal", 0) + type_distribution.get("table", 0)
                         + type_distribution.get("cross_doc", 0), len(self.dataset_rows),
                         type_distribution)

        TestEvalPipeline.metrics_first = metrics
        print(f"[EVIDENCE][D4-02/D4-04] N={metrics.get('N')} "
              f"top3HitRate={metrics.get('top3HitRate')}({metrics.get('top3HitRateNumerator')}/N) "
              f"top3ChunkHitRate={metrics.get('top3ChunkHitRate')} "
              f"citationAccuracy={metrics.get('citationAccuracy')} "
              f"crossDocHitRate={metrics.get('crossDocHitRate')}"
              f"({metrics.get('crossDocHitRateNumerator')}/{metrics.get('crossDocDenominator')}) "
              f"errored={metrics.get('errored')} unmet={iso_agent.dump(report.get('unmet'))}")

    # ------------------------------------------------------------------ T04 可复跑
    def test_04_run_eval_is_deterministic(self) -> None:
        """D4-05：同环境连跑两次，三指标与 N 完全一致（仅时间戳允许不同）。"""
        first = self.metrics_first or (self._run_eval("det1").get("metrics") or {})
        second_report = self._run_eval("run2")
        second = second_report.get("metrics") or {}
        for key in ("N", "top3HitRate", "top3ChunkHitRate", "citationAccuracy",
                    "crossDocHitRate", "citationPrecisionMicro", "errored", "noHitsCount"):
            self.assertEqual(first.get(key), second.get(key),
                             f"两次评测 {key} 必须一致: {first.get(key)} vs {second.get(key)}")
        print(f"[EVIDENCE][D4-05] run1/run2 一致: top3HitRate={second.get('top3HitRate')} "
              f"top3ChunkHitRate={second.get('top3ChunkHitRate')} "
              f"citationAccuracy={second.get('citationAccuracy')} "
              f"crossDocHitRate={second.get('crossDocHitRate')} N={second.get('N')}")

    # ------------------------------------------------------------------ T05 token 对比 + 诚实性
    def test_05_token_compare_and_honesty(self) -> None:
        """D4-03/D4-04：样本量=50、负降幅原样保留、baselineTokens 独立复算一致。"""
        report_dir = self.workdir / "token"
        proc = self._run(
            "run_token_compare.py",
            [
                "--base-url", self.agent.base_url,
                "--internal-token", iso_agent.INTERNAL_TOKEN,
                "--report-dir", report_dir,
            ],
        )
        self.assertEqual(proc.returncode, 0,
                         f"run_token_compare 退出码应为 0\nSTDOUT:\n{proc.stdout[-3000:]}\n"
                         f"STDERR:\n{proc.stderr[-3000:]}")
        payload = json.loads((report_dir / "token_compare.json").read_text(encoding="utf-8"))
        markdown = (report_dir / "token_compare.md").read_text(encoding="utf-8")
        summary = payload.get("summary") or {}
        meta = payload.get("meta") or {}
        per_question = payload.get("perQuestion") or []

        # 样本量与字段完整性
        self.assertEqual(int(summary.get("sampleSize") or 0), 50,
                         f"EVAL_TOKEN_SAMPLE_SIZE=50，实际 {summary.get('sampleSize')}")
        self.assertEqual(len(per_question), 50, "逐题明细必须与样本量一致")
        for item in per_question:
            for key in ("id", "type", "baselineTokens", "ragTokens", "dropRate"):
                self.assertIn(key, item, f"逐题缺 {key}: {item}")

        # 汇总口径
        for key in ("avgDropRate", "medianDropRate", "avgBaselineTokens", "avgRagTokens"):
            self.assertIn(key, summary, summary)
        self.assertIn("corpusBaselineTokens", summary, summary)
        self.assertGreater(int(meta.get("corpusChars") or 0), 0, meta)

        # 诚实性①：table 类负降幅必须原样保留（不得隐藏/取绝对值）
        by_type = summary.get("byType") or {}
        table_stats = by_type.get("table") or {}
        # 旧断言把「table 平均降幅必须为负」写死，那取决于 MockLLM 输出长度；
        # 模板长度调整后平均值可能转正，但诚实性要求不变：负样本数保留、
        # minDropRate 为负、markdown 数值与 JSON 一致且不被取绝对值。
        self.assertGreater(int(table_stats.get("negativeDropCount") or 0), 0, table_stats)
        self.assertGreater(int(summary.get("negativeDropCount") or 0), 0, summary)
        self.assertLess(float(summary.get("minDropRate") or 0.0), 0.0, summary)

        table_lines = [line for line in markdown.splitlines() if line.startswith("| table |")]
        self.assertTrue(table_lines, f"token_compare.md 缺 table 分类行:\n{markdown[:1200]}")
        cells = [cell.strip() for cell in table_lines[0].split("|")]
        self.assertAlmostEqual(float(cells[5]), float(table_stats.get("avgDropRate") or 0.0), places=4,
                               msg=f"markdown 中 table 的 avgDropRate 应与 JSON 一致（不得隐藏或取绝对值）: {table_lines[0]}")
        self.assertIn("负降幅", markdown, "报告必须显式说明负降幅现象")

        # 诚实性②：语料来源/字符数声明
        self.assertIn("自建样例/合成语料", str(meta.get("corpusSource")), meta)
        self.assertIn("自建样例/合成语料", markdown, "token_compare.md 必须声明语料来源")
        self.assertIn("语料总字符数", markdown, "必须给出语料规模，便于判断代表性")

        # 诚实性③：baselineTokens 独立复算（不复用 eval/common.py）
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        corpus_texts = {
            doc_id: "".join(str(item.get("text") or "") for item in items)
            for doc_id, items in (manifest.get("docs") or {}).items()
        }
        checked = 0
        for item in per_question:
            expected_docs = item.get("expectedDocIds") or []
            if len(expected_docs) != 1 or expected_docs[0] not in corpus_texts:
                continue
            recomputed = estimate_tokens(corpus_texts[expected_docs[0]])
            self.assertEqual(int(item["baselineTokens"]), recomputed,
                             f"{item.get('id')} baselineTokens 与语料字符折算不一致: "
                             f"{item['baselineTokens']} vs {recomputed}")
            baseline = max(1, int(item["baselineTokens"]))
            expected_drop = round((baseline - int(item["ragTokens"])) / baseline, 4)
            self.assertAlmostEqual(float(item["dropRate"]), expected_drop, places=3,
                                   msg=f"{item.get('id')} dropRate 计算不一致")
            checked += 1
        self.assertGreaterEqual(checked, 10, "独立复算样本量过少，交叉校验不充分")
        print(f"[EVIDENCE][D4-03/D4-04] 样本量={summary.get('sampleSize')} "
              f"avgDropRate={summary.get('avgDropRate')} medianDropRate={summary.get('medianDropRate')} "
              f"minDropRate={summary.get('minDropRate')} negativeDropCount={summary.get('negativeDropCount')} "
              f"table: n={table_stats.get('n')} avgDropRate={table_stats.get('avgDropRate')} "
              f"｜ 独立复算 baselineTokens 一致条数={checked} "
              f"｜ 语料总字符数={meta.get('corpusChars')}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
