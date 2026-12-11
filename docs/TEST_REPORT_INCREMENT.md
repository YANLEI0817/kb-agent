# 增量验收测试报告（v1.1 · 独立复核）

| 项 | 内容 |
|---|---|
| 报告人 | 严过关（Yan）· QA Engineer（以**新鲜视角**独立验证，非复述实现方结论） |
| 上游输入 | `docs/PRD_INCREMENT.md`（D1–D4 / E1–E17）、`docs/DESIGN_INCREMENT.md`（§5/§7/§8）、`docs/TEST_REPORT.md`（v1 基线 42 例）、增量源码与 `eval/` 六脚本 |
| 验证目标 | 证明代码**真能工作**（行为可判定 + 证据可复现），而非确认文件存在 |
| 结论 | **全绿**：`Ran 71 tests, OK`（既有 42 + 新增 29） |
| 智能路由判定 | **NoOne**（未发现源码缺陷；首跑 3 个失败均为**测试自身缺陷**，已由 QA 自修，见 §7） |
| 产出文件 | 新增 4 个测试模块（`test_parser_enhance` / `test_resource_guard` / `test_agent_routing` / `test_eval_pipeline`）+ 1 个隔离基础设施 `tests/iso_agent.py`；既有 9 个文件**零改动** |

---

## 1. 结论摘要

| 维度 | 结果 |
|---|---|
| 全量回归 | `python -m unittest discover -s tests -p 'test_*.py'` → **Ran 71 tests, OK**（46.6s） |
| 稳定性 | 连续两次全量回归均 OK（46.6s / 46.2s），无抖动、无偶发失败 |
| 既有基线（IG0 硬约束） | 单独运行 7 个既有模块 → **Ran 42 tests, OK**（25.6s） |
| 新增用例 | **29 例全绿**（解析 10 / 资源 7 / Agent 7 / 评测 5） |
| 源码缺陷 | **0**（无 Engineer 路由） |
| 测试缺陷 | 3 例（T05/T06/T07，均为测试侧构造问题，Round 1 内自修，见 §7） |
| 环境隔离 | 新增用例使用独立端口 8021–8027 + 独立 sqlite；`eval/reports/` 既有产物 mtime 未变（10:32） |
| 端口回收 | 全部释放（8001/8080/8021–8027 均无监听；测试进程退出后数秒内释放，实测无残留） |

---

## 2. 环境与运行方式

### 2.1 环境事实（实测）

```
Python 3.13.14 ｜ pdfplumber 0.11.11 ｜ pypdf 7.3.1 ｜ psutil 7.2.2 ｜ reportlab 可用
tesseract: None（无二进制 → OCR 只能验降级路径）
Java 25 ｜ jar 已重建（47MB，2026-12-11 10:02），未重编译
Docker CLI 可用 / daemon 不可用 → compose 仅 `docker compose config` 静态校验
宿主 SERVER__PORT=62599 覆盖 Spring 端口 → 启动 jar 必须 --server.port=8080
本机 HTTP_PROXY/HTTPS_PROXY 劫持 127.0.0.1 → 客户端 trust_env=False + 剔除代理变量
```

### 2.2 复跑命令

```bash
# 0) 归零：先停服务再清库（避免残留令牌桶/脏库）
rm -f agent/data/kb.sqlite3

# 1) 全量（自动化拉服务：agent 8001 + gateway 8080，并回收端口）
python -m unittest discover -s tests -p 'test_*.py'

# 2) 分层复跑（调试用）
python -m unittest tests.test_parser_enhance   -v
python -m unittest tests.test_resource_guard   -v
python -m unittest tests.test_agent_routing    -v
python -m unittest tests.test_eval_pipeline    -v
```

### 2.3 隔离设计（为什么新增用例不会污染既有 42 例）

部分断言必须改**进程级配置**（`MAX_CONCURRENT_EMBED=1` / `MEMORY_LIMIT_MB=1` /
`INTENT_CONFIDENCE_THRESHOLD=0.99`）或**屏蔽可选库**（pdfplumber / pypdf / psutil）。
若直接重启共享 8001，会清空内存向量库并影响既有断言。

因此新增 `tests/iso_agent.py`：为每个场景拉起「独立端口 + 独立 sqlite」的 uvicorn 子进程，
启动前可把模块置 `sys.modules[name] = None` 等价"未安装"；用例结束即 terminate 并等端口释放。
评测脚本全部用 `--base-url` 指向 8026、`--report-dir` 指向临时目录。

**隔离有效性证据**：`test_documents` 的 topK 断言与 `test_python_internal` 的
`citationIds` 在评测用例跑过之后仍全绿；`eval/reports/*` 的 mtime 仍为工程方产物时间（10:32）。

| 端口 | 用途 | 关键 env / 屏蔽 |
|---|---|---|
| 8021 | pdfplumber 缺失回退 | block `pdfplumber` |
| 8022 | 双引擎皆缺 | block `pdfplumber`,`pypdf` |
| 8023 | 内存超限 + 空向量库 | `MEMORY_LIMIT_MB=1` |
| 8024 | 向量化串行 | `MAX_CONCURRENT_EMBED=1` |
| 8025 | 阈值 0.99 全回落 | `INTENT_CONFIDENCE_THRESHOLD=0.99` |
| 8026 | 评测脚本专用 | 独立 sqlite（`doc_eval_*` 只进这里） |
| 8027 | psutil 缺失 | block `psutil` |

---

## 3. 用例清单（新增 29 例）

### 3.1 `tests/test_parser_enhance.py`（10 例 · D1-01..D1-06 / E1/E3/E4/E5）

| # | 用例 | 判定点 | 结果 |
|---|---|---|---|
| T01 | `test_01_pdfplumber_preferred_engine` | 200 + `engine=="pdfplumber"` + pagesProcessed=3 | PASS |
| T02 | `test_02_page_number_fidelity` | 3 页标记的 `locator.page` 3/3 正确 | PASS |
| T03 | `test_03_table_row_blocks_locator` | 2×3 表按行成块，`page/table/row/col` 正确 + 可检索命中 | PASS |
| T04 | `test_04_batches_for_120_pages` | `batches==3`、`pagesProcessed==120`、单批 ≤50 | PASS |
| T05 | `test_05_chunk_id_unique_across_paragraphs` | 3 段×>1000 字 → chunkCount==N 且去重数==N | PASS |
| T06 | `test_06_fallback_to_pypdf_when_pdfplumber_missing` | 屏蔽 pdfplumber → 200 + `engine=="pypdf"` | PASS |
| T07 | `test_07_both_engines_missing_returns_400` | 400 + `code=="UNSUPPORTED_FORMAT"` | PASS |
| T08 | `test_08_scanned_pdf_degrades_without_ocr` | 200 + `ocr==false` + `skippedPages>0` | PASS |
| T09 | `test_09_gateway_pdf_ingest_end_to_end` | 经 Java 网关上传 PDF → 200 + 透传 parserInfo | PASS |
| T10 | `test_10_corrupt_pdf_returns_400_without_stacktrace` | 400 `INVALID_PARAM`，无 `Traceback` | PASS |

### 3.2 `tests/test_resource_guard.py`（7 例 · D2-01/D2-02/D2-03/D2-04 / E10/E11/E12）

| # | 用例 | 判定点 | 结果 |
|---|---|---|---|
| T01 | `test_01_health_exposes_psutil_memory_and_embed` | `details.memory.monitor=="psutil"` + `embed`/`parser` 子结构 | PASS |
| T02 | `test_02_embed_peak_bounded_with_default_limit` | 3 并发入库全 200，`peak<=maxConcurrent==2`，无超时 | PASS |
| T03 | `test_03_max_concurrent_1_serializes_peak_to_one` | `MAX_CONCURRENT_EMBED=1` + 3 并发 → `peak==1` | PASS |
| T04 | `test_04_memory_limit_rejects_ingest_but_keeps_process_alive` | 入库 503 + health 200 + `memory.status=DOWN` + 进程存活 | PASS |
| T05 | `test_05_empty_vector_store_chat_is_degraded_not_silent` | 200 + `citationIds=[]` + `degraded=true` + `noHits=true` | PASS |
| T06 | `test_06_psutil_missing_degrades_monitor_without_false_down` | `monitor=="unavailable"` / `DISABLED`，不误报、不阻断 | PASS |
| T07 | `test_07_compose_restart_and_healthcheck_static` | `docker compose config` 含 restart + 网关探 `/health` | PASS |

### 3.3 `tests/test_agent_routing.py`（7 例 · D3-01/D3-02/D3-03 / E13/E14）

| # | 用例 | 判定点 | 结果 |
|---|---|---|---|
| T01 | `test_01_strong_signals_confidence_and_route` | 3 强信号 `conf>=0.55` 且 route 与 v1 一致 | PASS |
| T02 | `test_02_weak_signals_fall_back_to_retrieve` | 2 弱信号 `conf<0.55` + `fallback_to_retrieve` | PASS |
| T03 | `test_03_threshold_099_falls_back_all_strong` | 阈值 0.99 → 3 强信号全回落 `retrieve` | PASS |
| T04 | `test_04_ticket_fault_reroutes_to_retrieve` | 注入工单失败 → reroute 成功 + 引用非空 | PASS |
| T05 | `test_05_db_fault_reroutes_to_retrieve` | 注入 db 失败 → 同样 reroute（**对称**） | PASS |
| T06 | `test_06_double_fault_degrades_with_bounded_attempts` | 双失败 → `degraded=true` + `totalAttempts<=4` | PASS |
| T07 | `test_07_all_fault_never_retries_infinitely` | `faultInject=["all"]` 无无限重试 | PASS |

### 3.4 `tests/test_eval_pipeline.py`（5 例 · D4-01..D4-05 / E15/E16）

| # | 用例 | 判定点 | 结果 |
|---|---|---|---|
| T01 | `test_01_validate_dataset_exit_zero` | 退出码 0 + N/分布达标 + I4 抽样真实可回取 | PASS |
| T02 | `test_02_missing_field_exit_2_without_report` | 退出码 2 + **不生成报告** | PASS |
| T03 | `test_03_run_eval_report_contains_metrics_and_meta` | 报告含 N/三指标/6 项元信息 + 严口径 | PASS |
| T04 | `test_04_run_eval_is_deterministic` | 连跑两次指标完全一致 | PASS |
| T05 | `test_05_token_compare_and_honesty` | 样本量=50 + 负降幅保留 + baselineTokens 独立复算 | PASS |

---

## 4. 逐条证据（命令 + Status Code + Body）

### 4.1 D1 解析层

```text
[EVIDENCE][D1-01①] Status=200 docId=doc_eng_f2c1e886cc chunkCount=3
parserInfo={"format":"pdf","engine":"pdfplumber","ocr":false,"pagesProcessed":3,"batches":1,
 "failedBatches":0,"tableCount":0,"tableAligned":true,"skippedPages":0,"partial":false,
 "pageCount":3,"batchSize":50,"failures":[]}

[EVIDENCE][D1-02] docId=doc_page_01ca01ab3f chunkCount=3
markerPages={'PAGE1MARKER': 1, 'PAGE2MARKER': 2, 'PAGE3MARKER': 3} (3/3 正确)     ← 页码真实贯通

[EVIDENCE][D1-04①] docId=doc_tbl_0c81f4609a tableCount=1 tableAligned=True
rowBlocks={1:'doc_tbl_0c81f4609a#c0001', 2:'doc_tbl_0c81f4609a#c0002'}
hitTableChunks=['...#c0001','...#c0002']      ← 表格行块被检索命中（页 1/表 1/行 1-2/列 3）

[EVIDENCE][D1-05①] Status=200 docId=doc_big_044cf40b2c chunkCount=120
batches=3 pagesProcessed=120 batchSize=50   ← 120 页 = 3 批，单批 50 页上限成立

[EVIDENCE][D1-06] docId=doc_uniq_1e5465dc7c chunkCount=6 uniqueIds=6 uniqueTexts=6 expected=6
                                             ← 跨段落 chunkId 连续唯一（F12 已修）

[EVIDENCE][D1-01②/E3] pdfplumber 可用 engine=pdfplumber ｜ 屏蔽后 Status=200 engine=pypdf
chunkCount=1 parserInfo={"engine":"pypdf", ...}

[EVIDENCE][D1-01③/E4] Status=400
Body={"code":"UNSUPPORTED_FORMAT","data":null,
 "message":"不支持的文件格式: .pdf（可选库 pdfplumber 与 pypdf 均未安装）"}   ← 精确 400，非 500

[EVIDENCE][D1-03②/E1] Status=200 docId=doc_scan_a41f0a3b06 chunkCount=1
ocr=False skippedPages=1 pagesProcessed=2    ← 扫描页计入跳过但整体 200、其它页正常入库

[EVIDENCE][gateway-pdf-ingest] Status=200 docId=doc_gwpdf_1aa02ae858 chunkCount=3
parserInfo={"engine":"pdfplumber","pagesProcessed":3,...}   ← 调用方维度（Java 网关）同样生效

[EVIDENCE][E5] Status=400
Body={"code":"INVALID_PARAM","data":{...,"engine":"pypdf"},"message":"PDF 解析失败（文档无法打开）"}
（响应体不含 "Traceback"）
```

### 4.2 D2 资源健壮性

```text
[EVIDENCE][D2-02①/D2-01①] memory={"mB":101.84,"limitMb":1024,"status":"UP",
 "monitor":"psutil","percent":9.9}
embed={"maxConcurrent":2,"current":0,"peak":0,"queueTimeouts":0,"queueTimeoutS":30,...}
parser={"pdfEngine":"pdfplumber","ocr":"auto:unavailable","tableExtract":true,"batchPages":50}

[EVIDENCE][D2-01①③] 3 并发入库 statuses=[200,200,200]
embed={"maxConcurrent":2,"current":0,"peak":1,"queueTimeouts":0,"acquiredTotal":3,...}
                                             ← peak<=maxConcurrent；无失败/无死锁/无排队超时

[EVIDENCE][D2-01②] MAX_CONCURRENT_EMBED=1 3 并发 statuses=[200,200,200]
embed={"maxConcurrent":1,"current":0,"peak":1,"queueTimeouts":0,"acquiredTotal":3,...}
                                             ← 并发度 1 时峰值==1（串行证据）

[EVIDENCE][D2-02②/E10] 入库 Status=503
Body={"code":"DEP_UNAVAILABLE","data":{"memoryMb":60.76,"limitMb":1,"retryAfterMs":1000},
 "message":"服务内存占用超过阈值（60.76MB / 1MB），已拒绝新的入库任务，请稍后重试"}
｜ health Status=200 status=UP memory={"status":"DOWN","monitor":"psutil","percent":6081.0}
｜ 二次入库 Status=503 ｜ 进程仍存活 health=200        ← 拒绝重量级入口但进程不消失

[EVIDENCE][D2-04/E12] Status=200 vectorCount=0
result={"citationIds":[],"degraded":true,"noHits":true,"route":"retrieve",
 "answer":"...当前知识库未命中相关段落..."}       ← 空引用必须显式降级，不静默冒充正常

[EVIDENCE][D2-02③/E11] memory={"mB":0.0,"limitMb":1024,"status":"DISABLED",
 "monitor":"unavailable","percent":0.0} 入库 Status=200 chunkCount=3
                                             ← psutil 缺失不误报 DOWN、不阻断

[EVIDENCE][D2-03①②] docker compose config exit=0
kb-agent.restart=unless-stopped ｜ kb-gateway.restart=unless-stopped ｜ gateway healthcheck 探针含 /health
```

### 4.3 D3 Agent 决策

```text
[EVIDENCE][D3-01②/D3-03] 知识检索: route=retrieve conf=0.902 decision=tool retryCount=0 totalAttempts=1
｜ 数据库查询: route=db_query conf=0.902 decision=tool ｜ 工单创建: route=ticket_create conf=0.9462

[EVIDENCE][D3-01③] 帮我看看这个: conf=0.2 route=retrieve decision=fallback_to_retrieve citationCount=1
｜ 嗯那个东西: conf=0.2 route=retrieve decision=fallback_to_retrieve citationCount=1

[EVIDENCE][D3-01④] 阈值 0.99：知识检索 conf=0.902 -> route=retrieve fallback_to_retrieve
｜ 数据库查询 conf=0.902 -> route=retrieve fallback_to_retrieve
｜ 工单创建 conf=0.9462 -> route=retrieve fallback_to_retrieve   ← 阈值真实生效、可配

[EVIDENCE][D3-02①/E13] 注入 ticket_create -> route=retrieve toolName=knowledge_retrieve
degraded=False retryCount=1 rerouteCount=1 totalAttempts=3
citationIds=['doc_qa_route_fixture#c0000']        ← 自救成功，非降级

[EVIDENCE][D3-02-symmetry] 注入 db_query -> route=retrieve degraded=False rerouteCount=1
totalAttempts=3 citationIds=['doc_qa_route_fixture#c0000']

[EVIDENCE][D3-02②/E14] 双失败 -> degraded=True errorCode=DEP_UNAVAILABLE
retryCount=1 rerouteCount=1 totalAttempts=4        ← 尝试次数有界（≤4）

[EVIDENCE][D3-02③] 提交工单... degraded=True totalAttempts=4 rerouteCount=1
｜ 员工年假制度是什么？ degraded=True totalAttempts=2 rerouteCount=0
（后者本就走 retrieve，不做无意义 reroute —— 逻辑正确）
```

### 4.4 D4 评测

```text
[EVIDENCE][D4-01] exit=0 total=215 distribution={"normal":130,"table":45,"cross_doc":40}
sampleSizeAdequate=True remoteVerified=True remoteSampleSize=24   ← chunkId 经 I4 真实取回

[EVIDENCE][E15] exit=2 reportExists=False
stderrHead=[FAIL] 第 1 行(q001) 缺少必填字段: expected_answer_keywords

[EVIDENCE][D4-02/D4-04] N=215 top3HitRate=0.9814(211/N) top3ChunkHitRate=0.8977
citationAccuracy=0.9488 crossDocHitRate=0.825(33/40) errored=0
unmet=[{"metric":"crossDocHitRate","value":0.825,"target":0.92,"gap":0.095,"reason":"..."}]

[EVIDENCE][D4-05] run1/run2 一致: top3HitRate=0.9814 top3ChunkHitRate=0.8977
citationAccuracy=0.9488 crossDocHitRate=0.825 N=215

[EVIDENCE][D4-03/D4-04] 样本量=50 avgDropRate=0.3025 medianDropRate=0.427
minDropRate=-0.8988 negativeDropCount=10
table: n=17 avgDropRate=-0.1889 ｜ 独立复算 baselineTokens 一致条数=34 ｜ 语料总字符数=4093
```

---

## 5. 覆盖枚举（证明"不是只跑通一条路"）

| 维度 | 已覆盖 | 用例 |
|---|---|---|
| **对称：有/无依赖** | pdfplumber 有 → pypdf 有 → 双无 | D1 T01 / T06 / T07 |
| 对称：psutil 有/无 | `monitor=psutil` ↔ `monitor=unavailable` | D2 T01 / T06 |
| **对称：高/低置信** | 强信号 3 条 ↔ 弱信号 2 条 ↔ 阈值 0.99 | D3 T01 / T02 / T03 |
| **对称：成功/降级** | 工具成功 ↔ reroute 成功 ↔ 双失败降级 | D3 T01 / T04–T07 |
| 对称：不同工具 reroute | 工单工具 ↔ 数据库工具 | D3 T04 / T05 |
| **数据形态：空** | 空向量库问答、空 text 入库、损坏 PDF | D2 T05 / 既有 I2 / D1 T10 |
| 数据形态：超长 | 120 页 PDF、3 段×>1000 字 | D1 T04 / T05 |
| 数据形态：越界 | topK 越界钳制（既有）、内存超限 503 | 既有 I3 / D2 T04 |
| 数据形态：多段落 | 跨段落 chunkId 唯一 | D1 T05 |
| 数据形态：无文字层 | 扫描页降级 | D1 T08 |
| 数据形态：表格 | 2×3 行列成块 | D1 T03 |
| **调用方：Java 网关** | PDF 入库端到端 | D1 T09 |
| **调用方：Python 内部** | parser / health / agent / chat / eval 全部 | D1 D2 D3 D4（其余） |
| **分支：重试** | `retryCount==1` | D3 T04–T06 |
| **分支：reroute** | `rerouteCount==1` | D3 T04–T06 |
| **分支：兜底** | `degraded=true` + `DEP_UNAVAILABLE` | D3 T06/T07 |
| 分支：拒绝 | 400 / 503 / 退出码 2 | D1 T07/T10、D2 T04、D4 T02 |
| 指标口径 | 严格口径 `top3ChunkHitRate` 与宽口径并存 | D4 T03 |

---

## 6. 评测"诚实性"核对（重点，逐条给结论）

PRD IG8 / D4-04 要求"结论诚实"。**抽查的是数值是否被修饰，不是数值是否漂亮**。

| # | 核对项 | 结论 | 证据 |
|---|---|---|---|
| 1 | token 对比中 **table 类负降幅（-0.19）是否原样保留** | **原样保留，未隐藏** | JSON `byType.table.avgDropRate = -0.1889`；`minDropRate=-0.8988`；markdown `\| table \| 17 \| ... \| -0.1889 \| 10 \|`（测试断言该单元格以 `-` 开头）；md 含"出现负降幅（RAG 更费 token）的题数" |
| 2 | 报告是否含**样本量** | 含，且与数据集真实行数一致 | `sampleSizeN=215` == `wc -l eval/dataset.jsonl` = 215 |
| 3 | 是否含**"样例/合成语料"声明** | 含（JSON + MD 双处） | `corpusSource="自建样例/合成语料（决策 F，非生产语料）"`；md 第 1 条局限 |
| 4 | 6 项元信息是否齐全 | **齐全** | `sampleSizeN` / `corpusSource` / `ragMode=memory` / `generatedAt` / `topK=3` / `unmet[]` 全部存在，md 分节呈现 |
| 5 | `top3HitRate` 是否同时给**严口径** | **给了** | `top3ChunkHitRate=0.8977` 与 `top3HitRate=0.9814` 并列（差 8.4pp，说明宽口径靠 doc 命中抬高） |
| 6 | 未达标项是否**如实列出** | 如实，且只列真实未达标者 | 仅 `crossDocHitRate=0.825 < 0.92`，带归因；未把达标项塞进未达标列表，也未隐藏 |
| 7 | 数值是否由脚本计算（可复跑一致） | 是，两次跑完全一致 | T04：N/三指标/errored/noHits 逐项 equal |
| 8 | `baselineTokens` 与"语料字符折算"是否一致 | **一致（34 条独立复算）** | 测试用**自实现的** `ceil(cjk + other/4)` 对 `corpus_manifest.json` 全文复算，与脚本值逐条相等；`dropRate` 亦复算一致（places=3） |
| 9 | 是否披露语料规模（判断代表性） | 披露 | `语料总字符数 = 4093（chunk 数 = 49）` 写入 md 与 JSON |
| 10 | 是否隐瞒"memory 模式无语义召回" | 未隐瞒 | md 局限第 2 条明确 `HashEmbedding(256)` 只做字面 n-gram，题目有字面重合偏置 |

> 结论：**评测报告未发现修饰性陈述**。唯一需要读者注意的偏差是 `citationPrecisionMicro=0.3240`
> （微平均引用精度低），它同样原样出现在报告中，未被省略 —— 这与 `top3HitRate=0.9814` 的高值
> 形成对照，恰说明报告没有"只挑好看的数字"。
>
> 另注：`top3HitRate` 口径含"命中 expected_doc_ids 即算命中"，故 0.9814 偏高；
> 严口径 0.8977 才接近 v1 G1 的 88% 阈值 —— 两个数都给了，读者可自行取舍。

---

## 7. 智能路由判定：**NoOne**

### 7.1 判定依据

| 轮次 | 结果 |
|---|---|
| Round 1 | 首跑 10 例解析用例：7 pass / 3 fail（2 error + 1 failure） |
| 归因 | **全部为测试自身缺陷**（测试数据/基础设施问题），源码行为正确 |
| 处理 | QA 自修（未提交 Engineer），Round 1 内闭环 |
| Round 2（复跑 + 全量） | `Ran 71 tests, OK` |

### 7.2 3 例失败的归因明细（自我披露）

| 失败 | 现象 | 根因（测试侧） | 修复 |
|---|---|---|---|
| T05（两轮断言） | ①`expected 3 not >= 6` ②`uniqueTexts 5 != 9` | 构造的段落在**重复同一句**，滑窗切出的 chunk 文本天然相同，"文本互不相同"断言失去意义 | 改为每条句子带唯一序号（`第N段第MM条`） |
| T06/T07（各 1 例 error） | `ModuleNotFoundError: No module named 'app'` | 屏蔽库的启动脚本放在临时目录，`sys.path[0]` 变成临时目录，`app.main:app` 无法导入 | 启动脚本显式 `sys.path.insert(0, agent_dir)` |
| （附带加固） | 子进程启动失败时死等 120s | 等待就绪时未同时判断进程是否已退出 | 谓词改为"就绪 or 已退出"，失败即带日志尾部抛出 |

**源码缺陷 0 条**：所有断言期望值均来自 PRD/DESIGN 契约（状态码、字段名、语义标记），
实现返回与契约一致；未出现"断言对但实现错"的情形，故不路由 Engineer。

---

## 8. 已知限制与未验证项（如实披露，不得删除）

| # | 未验证 / 有保留 | 原因 | 影响面 |
|---|---|---|---|
| L1 | **OCR 成功路径**（D1-03①：`parserInfo.ocr=true` + 该页文本非空） | 本机无 `tesseract` 二进制（`shutil.which` 返回 None），`OcrAdapter.probe` 必然判定不可用 | 只证明"能降级 + 如实标注"，**不证明识别能力**（PRD O1 亦明确不承诺精度） |
| L2 | **real 模式**（Milvus / OpenAI / LangGraph） | 无凭据、无服务 | 全部 71 例均在 `RAG_MODE=memory` 下通过；real 模式路径零覆盖 |
| L3 | **Docker 容器级自愈**（D2-03③ 杀容器 → 自动重启） | 本机 Docker daemon 不可用 | 仅做 `docker compose config` 静态断言（restart/healthcheck/探针） |
| L4 | **D2-05 进程级 watchdog**（P1 可选） | 未纳入本轮断言范围 | `WATCHDOG_ENABLED=true` 的行为未验证 |
| L5 | **E7 分批部分成功**（`partial=true` + `failedBatches>=1`） | 需构造"某批抛异常而其余批正常"的畸形页；pdfplumber 对损坏页多表现为整体打开失败 | 仅覆盖"整篇打不开 → 400 INVALID_PARAM"（E5/E8 语义），未覆盖部分成功 |
| L6 | **E6 表格行列错位**（`tableAligned=false`） | pdfplumber 会按检测到的竖线归并列数，稳定构造"少一列"样本不现实 | `align_table` 的补空/并入末列逻辑未通过 HTTP 端到端验证 |
| L7 | **E9 排队超时 503**（`EMBED_QUEUE_TIMEOUT_S` 触发） | 哈希向量化耗时在毫秒级，无法在不改实现的前提下稳定制造"排队超时" | 只验证"未超时请求全部 200 且 `queueTimeouts==0`" |
| L8 | **`peak==2` 未观测到** | 单次入库只 acquire 一次闸门（整批），且哈希向量化极快，3 并发实测 `peak=1` | 断言按 PRD 取 `peak<=maxConcurrent`；`MAX_CONCURRENT_EMBED=1` 时 `peak==1` 有强证据（3 并发全 200 且峰值恒 1） |
| L9 | **评测指标不代表生产** | 语料仅 4093 字符（自建/合成），题目由语料模板化生成 | `top3HitRate=0.9814` 偏高源于字面重合；token 降幅因语料小而被放大（table 类甚至为负） |
| L10 | Python 版本 | 实测 3.13.14 | PRD 声明 3.11+，未在 3.11 上回归 |
| L11 | `citationPrecisionMicro=0.3240` | 微平均口径下 Top-3 引用大量落在非标注 chunk | 这是**真实低分**，已原样出现在报告（非缺陷，属 memory 模式召回特性） |

> 另需提示：本轮"重启后无向量"这一 D2-04 语义，是通过**全新空库进程**（8023）验证的
> （等价于 memory 模式重启后的状态），而非真的 `kill` 后重启带数据进程；结论等价，
> 但严格意义上的"重启演练"由既有 `test_zz1_degradation` 覆盖网关侧降级。

---

## 9. 与既有 42 例的关系（IG0 回归保护）

| 检查 | 结果 |
|---|---|
| 既有 9 个测试文件是否被修改 | **未修改**（mtime 仍为 08:54–09:17，早于本轮） |
| 既有 42 例单独运行 | `Ran 42 tests in 25.604s / OK` |
| 全量 71 例 | `Ran 71 tests in 46.551s / OK` |
| 新增用例是否污染既有断言 | 无：评测走 8026 独立库；资源用例走 8023/8024/8027；`test_documents` 的 topK 与 `test_python_internal` 的 `citationIds` 全绿 |
| `eval/reports/` 既有产物 | 未被覆盖（mtime 10:32:01 / 10:32:03 / 10:31:50，均早于本轮测试） |

---

## 10. 一句话结论

增量四项（D1 解析层 / D2 资源健壮性 / D3 Agent 决策 / D4 评测）在**可判定的范围内全部成立**：
各 P0 判定点均有独立证据（逐条见 §3/§4），评测报告的"诚实性"经 34 条独立复算与负值保留检查**未发现修饰**；
遗留风险集中在"依赖缺失/规模不足导致无法构造"的场景（OCR 成功、real 模式、容器级自愈、
部分成功分批、排队超时），已在 §8 逐条披露，不构成交付阻塞，但**不应被理解为已验证**。
