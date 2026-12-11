# token 对比报告（RAG Top-3 vs 全文基线，增量 v1.1）

## 1. 元信息

- 样本量 = **50**（EVAL_TOKEN_SAMPLE_SIZE = 50，不足取实际值）
- 语料来源 = 自建样例/合成语料（决策 F，非生产语料）
- RAG_MODE = memory ｜ Embedding = HashEmbedding
- 运行时间戳 = 2026-12-11T02:32:03Z
- 检索 TopK = 3
- EVAL_DATASET_PATH = `E:\实习\eval\dataset.jsonl`
- 语料总字符数 = **4093**（chunk 数 = 49）
- corpusBaselineTokens（全部语料拼接）= **3727**

## 2. token 口径

```
estimate_tokens(text) = ceil(cjk + other/4)，其中 cjk = 文本中 U+4E00–U+9FFF 汉字个数，other = len(text) - cjk。即中文 1 字符≈1 token、非中文 4 字符≈1 token（PRD Q4）。
baselineTokens(q) = estimate_tokens(该题 expected_doc_ids 对应语料全文)
ragTokens(q)      = estimate_tokens(join(Top-K 命中段落)) + estimate_tokens(answer)
dropRate(q)       = (baselineTokens - ragTokens) / baselineTokens
```

## 3. 汇总

| 指标 | 值 |
| --- | --- |
| 样本量 | 50 |
| avgBaselineTokens | 1243.20 |
| avgRagTokens | 623.36 |
| **avgDropRate** | **0.3025** |
| **medianDropRate** | **0.4270** |
| minDropRate / maxDropRate | -0.8988 / 0.7747 |
| 出现负降幅（RAG 更费 token）的题数 | 10 |

### 分类别降幅

| 类别 | n | avgBaselineTokens | avgRagTokens | avgDropRate | 负降幅题数 |
| --- | --- | --- | --- | --- | --- |
| normal | 17 | 2113.00 | 707.12 | 0.6654 | 0 |
| table | 17 | 415.00 | 493.41 | -0.1889 | 10 |
| cross_doc | 16 | 1199.00 | 672.44 | 0.4392 | 0 |

> 负降幅说明：当目标文档本身很短（如 ``table.pdf`` 全文仅 532 字符）时，「整篇塞入」的基线 token 本就很低，而 RAG 侧还要额外计入 MockLLM 回显引用段落的答案 token，于是 RAG 反而更费 token。这是**如实测得的结论**，不做任何裁剪或凑数。

## 4. 逐题明细（前 10 条，全量见 JSON）

| id | type | baselineTokens | ragTokens | dropRate | 语料字符数 |
| --- | --- | --- | --- | --- | --- |
| q001 | normal | 2113 | 790 | 0.6261 | 2256 |
| q131 | table | 415 | 328 | 0.2096 | 532 |
| q176 | cross_doc | 1199 | 689 | 0.4254 | 1305 |
| q002 | normal | 2113 | 783 | 0.6294 | 2256 |
| q132 | table | 415 | 321 | 0.2265 | 532 |
| q177 | cross_doc | 1199 | 678 | 0.4345 | 1305 |
| q003 | normal | 2113 | 763 | 0.6389 | 2256 |
| q133 | table | 415 | 788 | -0.8988 | 532 |
| q178 | cross_doc | 1199 | 718 | 0.4012 | 1305 |
| q004 | normal | 2113 | 817 | 0.6133 | 2256 |

## 5. baselineTokens 抽验说明

`baselineChars` 为对应语料全文字符数，`baselineTokens` 由
`ceil(cjk + other/4)` 折算；抽验方法：取任一题的 `baselineChars`，
用 `python -c "import eval.common as c; print(c.estimate_tokens(open(path).read()))"`
复算即得同一数值。
