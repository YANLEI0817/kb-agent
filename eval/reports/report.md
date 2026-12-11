# 检索评测报告（增量 v1.1）

## 1. 元信息

- 样本量 N = **215**（sampleSizeAdequate = true）
- 语料来源 = 自建样例/合成语料（决策 F，非生产语料）
- RAG_MODE = memory ｜ Embedding = HashEmbedding ｜ Reranker = RuleReranker
- 运行时间戳 = 2026-12-11T02:32:01Z
- 检索 TopK = 3
- EVAL_DATASET_PATH = `E:\实习\eval\dataset.jsonl`
- EVAL_CORPUS_DIR = `E:\实习\eval\corpus`
- 类别分布 = normal=130 table=45 cross_doc=40（下限 normal>=120 / table>=40 / cross_doc>=40）
- 语料总字符数 = 4093（chunk 数 = 49）
- duplicateIngest = 0

## 2. 指标（脚本计算值，禁止手改）

| 指标 | 值 | 分子/分母 |
| --- | --- | --- |
| top3HitRate | 0.9814 | 211/215 |
| top3ChunkHitRate（严口径，补充） | 0.8977 | 193/215 |
| citationAccuracy | 0.9488 | 204/215 |
| citationPrecisionMicro（DESIGN §7.3） | 0.3240 | 209/645 |
| crossDocHitRate | 0.8250 | 33/40（分母=跨文档题数） |
| errored / noHitsCount | 0 / 0 | — |

## 3. 分类别 top3HitRate

| 类别 | n | top3HitRate | top3ChunkHitRate |
| --- | --- | --- | --- |
| normal | 130 | 0.9923 | 0.9769 |
| table | 45 | 0.9333 | 0.8667 |
| cross_doc | 40 | 1.0000 | 0.6750 |

## 4. 未达标项列表

| 指标 | 实测 | 阈值 | 差距 | 归因 |
| --- | --- | --- | --- | --- |
| crossDocHitRate | 0.8250 | 0.92 | 0.0950 | 跨文档要求 Top-3 同时覆盖两篇文档；Top-3 只有 3 个槽位，另一篇的依据段落容易被同文档其它段落挤占 |

## 5. 局限声明

1. 语料为**自建样例/合成语料**（决策 F），非企业真实文档，结论不可外推到生产语料。
2. ``RAG_MODE=memory`` 使用 ``HashEmbedding(256)``（字符级 bi/tri-gram 哈希）与 ``RuleReranker``，**不具备语义召回能力**；题目由语料句子模板化生成，存在字面重合偏置，命中率偏高不代表生产表现。
3. 评测只覆盖「检索是否命中标注段落」，不评价答案生成质量（LLM 为 MockLLM）。
4. ``expected_chunk_ids`` 由服务端同一条分块路径离线复算得到，若语料文件或 ``chunk_size/chunk_overlap`` 变更，需重新执行 make_dataset。
5. 单题异常按 E17 计为未命中并记录 ``error``，不中断整体评测。

## 6. 逐题明细

完整逐题明细见 `report.json` 的 `perQuestion[]`；下表为前 10 条摘要。

| id | type | 命中 | 原因 | Top-1 chunkId |
| --- | --- | --- | --- | --- |
| q001 | normal | Y | chunk_hit | doc_eval_policy#c0001 |
| q002 | normal | Y | chunk_hit | doc_eval_policy#c0001 |
| q003 | normal | Y | chunk_hit | doc_eval_policy#c0001 |
| q004 | normal | Y | chunk_hit | doc_eval_policy#c0002 |
| q005 | normal | Y | chunk_hit | doc_eval_policy#c0002 |
| q006 | normal | Y | chunk_hit | doc_eval_policy#c0003 |
| q007 | normal | Y | chunk_hit | doc_eval_policy#c0003 |
| q008 | normal | Y | chunk_hit | doc_eval_policy#c0003 |
| q009 | normal | Y | chunk_hit | doc_eval_policy#c0003 |
| q010 | normal | Y | chunk_hit | doc_eval_policy#c0004 |

### 指标口径

```
top3HitRate            = |{q: Top-K ∩ expected_chunk_ids ≠ ∅ 或 Top-K.docId ∩ expected_doc_ids ≠ ∅}| / N
top3ChunkHitRate       = |{q: Top-K ∩ expected_chunk_ids ≠ ∅}| / N
citationAccuracy       = |{q: Top-K 任一 text 含 expected_answer_keywords 之一}| / N
citationPrecisionMicro = Σ|hits ∩ expected_chunk_ids| / Σ|hits|
crossDocHitRate        = |{q ∈ cross_doc: expected_doc_ids ⊆ docs(Top-K)}| / |cross_doc|
分母为 0 → 记 0.0 并计入 noHitsCount；errored 题计入分母（未命中）
```
