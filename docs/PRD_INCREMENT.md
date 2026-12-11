# 企业知识库智能问答 Agent 平台 — 增量 PRD（v1.1）

| 项 | 内容 |
|---|---|
| 文档版本 | v1.1（增量，待评审） |
| 作者 | 许清楚（Xu）· Product Manager |
| 上游输入 | `docs/PRD.md` v1.0、`docs/DESIGN.md` v1.0、`docs/TEST_REPORT.md`（42/42）、既有源码 `agent/app/`、`docker-compose.yml` |
| 语言 | 中文 |
| 项目标识 | `enterprise_kb_agent`（沿用，不新建项目） |
| 技术栈 | 沿用 v1：Java 17 / Spring Boot 3.4.5 / WebFlux；Python 3.11+ / FastAPI；新增可选依赖 pdfplumber / psutil / pytesseract |
| 交付性质 | **增量开发**：v1 已交付且 42/42 通过，本文件只补 D1–D4 四组缺口，**不改写 v1 契约** |
| 范围声明 | 本文只定义"要做什么 + 怎么判定做完"，不含实现细节（由 DESIGN_INCREMENT 承接） |

---

## 0. 现状事实基线（增量起点，供架构师对齐）

下列事实来自对既有代码的核对，是 D1–D4 缺口的直接证据；每条都可判定、可复现。

| # | 事实 | 证据位置 | 与增量需求的关系 |
|---|---|---|---|
| F1 | PDF 仅走 `pypdf`，缺库即 `UNSUPPORTED_FORMAT` | `agent/app/parsing/parser.py:74-92` | D1.1 需改为 pdfplumber 优先 |
| F2 | PDF 真实页码被丢弃：`_parse_pdf` 把页码编码进 offset，但 `_to_documents` 固定 `page=1` | `parser.py:91` + `parser.py:145` | D1.3/D1.1 要求 locator 带真实 `page`，**含既存缺陷修复** |
| F3 | 无 OCR 能力；PDF 无文字层时该页产出空段落，静默丢失 | `parser.py:86-92` | D1.2 |
| F4 | 无表格抽取能力（`pypdf` 无 `extract_tables`） | `parser.py` 全文 | D1.3 |
| F5 | 解析一次性读全量字节并全量产出段落，无分批 | `parser.py:33-64`、`api.py:99-106` | D1.4 |
| F6 | 向量化一次性全量调用 `embedding.embed([...])`，无并发限制、无分批 | `api.py:121` | D2.1（及 D1.4 的分批落地） |
| F7 | 无内存监控、无 psutil 依赖、`/health` 无内存字段 | `agent/app/api.py:394-409`、`agent/requirements.txt` | D2.2 |
| F8 | 编排层无 `restart:` 策略（`healthcheck` 仅 kb-agent 与 mysql 有） | `docker-compose.yml` 全文（无 `restart` 键） | D2.3 |
| F9 | 路由为纯关键词、返回 `str`，**无置信度** | `agent/app/agent/graph.py:56-65` | D3.1 |
| F10 | 工具失败重试 1 次后**直接兜底**，无 reroute 回检索 | `graph.py:205` → `_fallback()` | D3.2 |
| F11 | 无 `eval/` 目录、无标注集、无评测脚本、无 token 对比脚本 | 工作区目录列表 | D4 全部 |
| F12 | **既存缺陷（增量前置项）**：`Chunker.chunk()` 每个 `Document` 内部 `index` 从 0 归零，同一 docId 的多段落会生成**重复 chunkId** | `agent/app/parsing/chunker.py:22`、`chunker.py:36`、`chunker.py:51-61` | D1.3 表格分段、D4.2 评测引用比对都依赖 chunkId 唯一，必须先修 |

> F12 说明：v1 未暴露该问题，因为测试入库文本多为单段落（`chunkCount=5` 来自单段滑窗）。D1.3 一旦引入"表格按行产出多段落"，chunkId 冲突将立刻导致引用串号与评测口径失真。故列为 P0 前置。

---

## 1. 增量目标（可度量）

| 编号 | 目标 | 度量口径 | 验收阈值 | 优先级 |
|---|---|---|---|---|
| IG0 | **既有能力零回归** | `python -m unittest discover -s tests -p 'test_*.py'` | **42/42 通过（硬约束，不因增量新增字段/逻辑而失败）** | P0 |
| IG1 | PDF 正文提取可靠且引擎可切换 | 3 类 PDF 样本（文字版/扫描版/含表格）× 3 种依赖组合（pdfplumber 有/仅 pypdf/两者皆无） | 9 组场景行为**全部**符合 §3 的 D1-01/02/03/04 判定；不出现 500 | P0 |
| IG2 | 大文件不再一次性全读 | 120 页 PDF 入库 | 批次数 = `ceil(页数/BATCH_PAGES)` = 3，单批页数 ≤50，`chunkCount>0` | P0 |
| IG3 | 资源占用有界、超限不静默崩溃 | ①并发观测 ②人为压低 `MEMORY_LIMIT_MB` | ①`embedConcurrencyPeak ≤ 2` ②超阈值请求返回 503 + `/health` 标 DOWN，且**进程存活**（后续 `/health` 仍 200） | P0 |
| IG4 | 进程异常后可自愈并恢复服务 | compose 静态断言 + 进程级注入 | `docker compose config` 含 `restart`/`healthcheck`；重启后问答接口非 500、语义标记正确（见 D2-04） | P0 |
| IG5 | 意图路由有置信度且可拦低置信 | 弱信号/强信号各 10 条探针 | 强信号 `intentConfidence ≥ 0.55` 且路由不变；弱信号 `< 0.55` 回落 `retrieve`；阈值改 0.99 后强信号亦回落 | P0 |
| IG6 | 工具有界失败后先自救再兜底 | 故障注入 2 组 | 组1（仅工单工具失败）→ `route=retrieve`、`degraded=false`、`citationIds` 非空；组2（工具+检索均失败）→ `degraded=true`；两组 `retryCount ≤ 1` 且总尝试次数有界 | P0 |
| IG7 | 指标可被真实复现 | 样例标注集 + 两个脚本 | 脚本可单命令复跑；报告含 N、Top-3 命中率、引用准确率、跨文档命中率、token 降幅，数值由脚本计算且与抽验一致 | P0 |
| IG8 | 结论诚实 | 报告自检 | 报告必含样本量、语料来源、mode、未达标项；无主观数字、无截图替代数值 | P0 |

> **不设"必须达到 v1 G1 阈值（88%/92%）"的门禁**。memory 模式哈希向量无语义召回，强行设阈值会诱导调参凑数。IG7 要求是"**可复现 + 如实报告**"，实测值低于 88% 时按 D4-04 如实披露原因，不视为不通过（详见 §9 局限）。

---

## 2. 用户故事（增量部分）

- **US-I1**：作为管理员，我上传扫描版 PDF 后希望系统要么抽取到文字、要么明确告诉我"该页无文字层且未启用 OCR"，以便我知道知识为什么缺失。
- **US-I2**：作为管理员，我上传含制度表格的 PDF 后希望表格内容能被检索到，而不是只剩表名，以便"报销额度是多少"这类问题能命中表格行。
- **US-I3**：作为管理员，我上传 300 页手册时希望系统分批处理，以便内存不被打满、服务不整体挂掉。
- **US-I4**：作为运维，我希望内存超限时系统**拒绝新任务但保持存活**，以便我能看到告警而不是面对一个消失的进程。
- **US-I5**：作为员工，我提问"帮我看看这个"这类模糊问题时，希望系统老实走知识检索而不是硬塞一个数据库查询结果。
- **US-I6**：作为质量负责人，我希望有一套可复跑的评测，以便用数字回答"改动之后检索到底变好还是变差了"。

---

## 3. 增量需求池（D1–D4）

优先级：P0 = 必须交付（可判定）；P1 = 应该交付；P2 = 可选。每条均给**可判定验收标准**与**现状缺口**。

### 3.1 D1 解析层增强

| 编号 | 需求 | 优先级 | 现状 | 可判定验收标准 |
|---|---|---|---|---|
| **D1-01** | PDF 正文提取：**pdfplumber 优先**，缺失回退 pypdf；两者都缺 → `400 UNSUPPORTED_FORMAT` | P0 | F1 | ①装 pdfplumber：入库文字版 PDF → 200，`parserInfo.engine="pdfplumber"`；②卸载 pdfplumber 保留 pypdf → 200，`engine="pypdf"`；③两者皆卸 → **400 且 `code=="UNSUPPORTED_FORMAT"`**（精确匹配，非 500） |
| **D1-02** | 页码保真：`locator.page` 必须是真实物理页码（1 起） | P0 | F2（含既存缺陷） | 构造 3 页 PDF，第 n 页含唯一标记 `PAGE{n}MARKER`；入库后凭 `chunkId` 调 I4 → 含该标记的 chunk，其 `locator.page == n`。3/3 正确 |
| **D1-03** | 扫描页 OCR：**可选适配器**，`pytesseract`+`tesseract` 均存在才启用；缺失/关闭时降级并标注，不阻断其它格式 | P1 | F3 | ①OCR 可用 + `OCR_ENABLED=true`：扫描版 PDF → 200，该页 `parserInfo.ocr=true` 且对应 chunk 文本非空；②OCR 缺失或 `OCR_ENABLED=false`：同文件 → **200 不报错**，`parserInfo.ocr=false`，无文字层页计入 `skippedPages`，其它页正常入库；③OCR 模式下 OCR 失败单页 → 该页计入 `skippedPages`，整体仍 200 |
| **D1-04** | 表格结构化：`pdfplumber.extract_tables` 抽取表格，**按行列拼为可检索文本**，locator 带 `page/table/row`；行列错位按列对齐 | P0 | F4 | ①2 行 × 3 列文字型表格 PDF → 入库后存在 chunk：文本含表头与单元格内容；`locator.page=1`、`locator.table=1`、`locator.row∈{1,2}` 且 2 行各至少 1 条；凭该 chunkId 检索（I3）能命中"表头词 + 行内容"问题至少 1 次；②错位样本（第 2 行少 1 列）→ 输出仍为 3 列（缺列补空串），`parserInfo.tableAligned=false`；③表格页同时有正文 → 正文与表格 chunk 都在，`chunkCount` 大于纯正文情况 |
| **D1-05** | 大文件分批：每 `BATCH_PAGES=50` 页一批解析，分批产出，避免一次性全读 | P0 | F5 | ①120 页 PDF → `parserInfo.batches==3`，`parserInfo.pagesProcessed==120`，单批页数 ≤50，`chunkCount>0`；②注入某批异常（畸形页）→ **200** + `parserInfo.failedBatches≥1` + `partial=true`，其余批 chunk 可被 I3 检索到；③全部批失败 → 400 `INVALID_PARAM`（"文档无可解析内容"），非 500 |
| **D1-06** | chunkId 全局唯一：同一 docId 下跨段落/跨表格行**连续唯一编号** | P0 | **F12（既存缺陷）** | 构造 3 段落 × 每段 >512 字符的文档入库 → `chunkCount = N`，且 `len({chunkId}) == N`（去重数等于总数）；对每个 chunkId 调 I4 均 200 且文本互不相同；**I4 取回文本必为该文档原文子串** |

> D1-06 为 D1-04 与 D4-02 的硬前置：表格按行分段会放大 chunkId 冲突，评测的 `expected_chunk_ids` 比对将不可信。

### 3.2 D2 资源健壮性

| 编号 | 需求 | 优先级 | 现状 | 可判定验收标准 |
|---|---|---|---|---|
| **D2-01** | 向量化并发限制为 `MAX_CONCURRENT_EMBED=2`（信号量） | P0 | F6 | ①入库一个 ≥3 批文档，`/health` 或日志暴露 `embedConcurrencyPeak`，断言 `≤2`；②设 `MAX_CONCURRENT_EMBED=1` → 峰值 `==1`（串行证据）；③并发提交 3 个入库请求 → 全部 200，无失败、无死锁（超时上限内完成） |
| **D2-02** | 内存监控：`psutil` 可选；阈值可配，超阈值**记录 + 拒绝新任务/降级**，不静默崩溃 | P0 | F7 | ①`psutil` 已装：`/health` 含 `details.memory{mB, limitMb, status, monitor:"psutil"}`；②`MEMORY_LIMIT_MB` 设为极小值（如 1）→ 新入库请求返回 **503 `DEP_UNAVAILABLE`**，`/health` 仍 **200** 且 `details.memory.status=="DOWN"`，进程存活，问答接口仍可用；③`psutil` 卸载 → `/health` `monitor:"unavailable"`，服务正常（不阻断、不误报 DOWN） |
| **D2-03** | OOM 自愈（编排层）：容器 `restart: unless-stopped` + 健康检查；重启后服务恢复 | P0 | F8 | ①`docker compose config` 输出中 `kb-agent`、`kb-gateway` 均含非空 `restart` 与 `healthcheck`（静态断言，无需 daemon）；②`kb-gateway` 健康检查以 `/health`（白名单端点，无需 Token）为探针；③重启流程手工演练：杀进程 → 重新拉起 → 60s 内 `/internal/health` 与 `/health` 均 200 |
| **D2-04** | 重启后问答语义正确：**不得静默冒充正常** | P0 | 新增 | 重启后（memory 模式，向量在内存已丢失）：`POST /api/v1/chat/stream` → **200 且非 500**；`done.citationIds` 允许为空，但此时 `done.degraded==true`（或显式 `noHits=true`）**必须成立**；重启后 `/health` 报告 `vectorCount` 真实值（0 或快照恢复值），不得虚报 |
| **D2-05** | 进程级 watchdog（可选）：父进程检测子进程退出并重启 | P1 | 新增 | `WATCHDOG_ENABLED=true` 启动 → 杀掉子进程 → 10s 内 `/internal/health` 恢复 200；`false` 时无 watchdog 进程存在（`psutil` 缺失时 watchdog 自禁用并记录 `monitor="unavailable"`，不阻断启动） |

> D2-04 是本轮最容易被"糊过去"的一条：v1 的 memory 向量库进程内存储，重启即空。若不显式标记，用户会拿到"看似正常但零引用"的答案，比报错更危险。故把"诚实标记"写成 P0 硬判据。向量快照持久化列为 P1 决策（§4 决策 C）。

### 3.3 D3 Agent 决策质量

| 编号 | 需求 | 优先级 | 现状 | 可判定验收标准 |
|---|---|---|---|---|
| **D3-01** | 意图路由输出**置信度**；低于 `INTENT_CONFIDENCE_THRESHOLD`（默认 0.55）时**转回知识检索** | P0 | F9 | ①`/internal/agent/invoke` 响应新增 `intentConfidence`（float，`[0,1]`，4 位小数）与 `routingDecision`（`"tool"`/`"fallback_to_retrieve"`）；②强信号样本（"提交工单"、"查询研发部员工人数"、"年假制度是什么"）→ `intentConfidence ≥ 0.55` 且 `route` 与 v1 一致；③弱信号样本（"帮我看看这个"、"嗯那个东西"）→ `intentConfidence < 0.55` 且 `route=="retrieve"`、`routingDecision=="fallback_to_retrieve"`；④`INTENT_CONFIDENCE_THRESHOLD=0.99` → 三类强信号全部回落 `retrieve`（证明阈值真实生效、可配） |
| **D3-02** | 工具失败 **重试 1 次**后仍失败 → **转回知识检索（reroute）**；检索再失败才兜底降级 | P0 | F10 | ①注入工单工具失败 → 响应 `route=="retrieve"`、`toolName=="knowledge_retrieve"`、**`degraded==false`**、`citationIds` 非空、`retryCount==1`、`rerouteCount==1`；②工具与检索**同时**失败 → `degraded==true`、`errorCode=="DEP_UNAVAILABLE"`、`retryCount==1`、`rerouteCount==1`、`totalAttempts` 有界（**≤4**，即每工具首次+1 次重试共 2 轮）；③任何注入下均**不得**出现无限重试（`totalAttempts` 严格 ≤4） |
| **D3-03** | 路由回归保护：既有三类样本路由结果**不变** | P0 | — | `tests/test_agent.py` 5 例全绿；三类问题 `route` 分别为 `retrieve`/`db_query`/`ticket_create`，与 v1 一致（置信度不得改变既有判定） |

> **口径澄清（避免与 v1 冲突）**：`retryCount` 语义**保持不变** = 首个工具的重试次数（上限 1）；新增 `rerouteCount`、`totalAttempts` 承载新增行为。v1 断言 `retryCount==1` 的验收点因此不受影响。

### 3.4 D4 评测

| 编号 | 需求 | 优先级 | 现状 | 可判定验收标准 |
|---|---|---|---|---|
| **D4-01** | 标注集：约 200 条样例问答（常规/表格/跨文档三类），JSONL，含 `question/expected_doc_ids/expected_chunk_ids/expected_answer_keywords`（+`type/id`） | P0 | F11 | `python eval/validate_dataset.py` 退出码 0；打印实际条数与三类分布；**实际条数 ≥200**，字段齐全率 100%，`type` ∈ {normal, table, cross_doc}，每类 ≥40（normal ≥120）；`expected_chunk_ids` 必须能在入库后真实取回（校验脚本对每条抽样验证存在性） |
| **D4-02** | 评测脚本：比对标准答案段落与检索结果，计算 **Top-3 命中率**、**引用准确率**；**跨文档问题检测**（是否命中多文档依据） | P0 | F11 | `python eval/run_eval.py` 单命令产出 `eval/reports/report.{json,md}`，含：`N`、`top3HitRate`、`citationAccuracy`、`crossDocHitRate`（分母=跨文档题数）、逐题明细（含命中/未命中原因）；三条指标均由脚本计算，人工抽验 5 条明细与 I3 实检结果一致 |
| **D4-03** | token 对比：50 问 vs "全文塞入上下文"基线，计算单次问答 token 降幅 | P0 | F11 | `python eval/run_token_compare.py` 产出 `token_compare.{json,md}`：每题 `baselineTokens`、`ragTokens`、`dropRate`，汇总 `avgDropRate`、`medianDropRate`；人工抽验 2 题的 baselineTokens 与"语料全文字符折算"一致（口径写在报告中）；样本量 = 50（不足则如实标注实际值） |
| **D4-04** | 指标口径：样例集实测，报告**真实数值 + 样本量**，不硬凑截图数字 | P0 | F11 | 报告必含 6 项元信息：`样本量N`、`语料来源（样例/合成）`、`RAG_MODE`、`运行时间戳`、`检索 TopK`、`未达标项列表`；**不含**任何无出处的数字；若 `top3HitRate < 88%` 必须原样列出并给原因（哈希向量无语义召回）；禁止手改 json/md 数值（脚本重跑结果应一致） |
| **D4-05** | 评测可复跑（确定性） | P1 | F11 | 同一环境连续跑 2 次，`top3HitRate` 完全一致（哈希向量确定性），报告差异仅 `运行时间戳` |

---

## 4. 关键方案取舍（候选 ≥2 + 取舍 + 推荐 + 撤销条件）

| # | 决策点 | 候选 A | 候选 B | 取舍 | 推荐 | 撤销条件 |
|---|---|---|---|---|---|---|
| **A** | PDF 引擎策略 | 仅 pdfplumber（删 pypdf） | **pdfplumber 优先 + pypdf 回退**（保留 v1 路径） | A 代码少但直接破坏 v1 的"缺库降级"承诺（现有 42 用例中 TXT 上传依赖降级语义，PDF 同类承诺需保持）；B 多一层分支但零回归、且 pdfplumber 本身缺失场景常见 | **B** | pdfplumber 成为基线必装依赖（requirements 不再可选） |
| **B** | OCR 启用策略 | 默认关闭（必须显式 `OCR_ENABLED=true`） | **`auto`：探测到 pytesseract+tesseract 才启用** | 默认关闭最安全但用户上传扫描件时"静默丢页"体验差；`auto` 兼顾"不装不坏 + 装了就用"，缺探测失败即视同关闭 | **B（`OCR_ENABLED=auto` 为默认）** | 生产要求 OCR 绝不隐式启用（合规/性能） |
| **C** | 重启后向量是否持久化 | 不持久化：重启后标注 `degraded=true`，用户重传 | **JSON 快照落盘**（P1）：docstore 同目录快照，启动加载，`vectorCount` 真实恢复 | A 零成本但重启后问答能力实际降级；B 增加约百行代码与快照一致性风险（快照与 SQLite 不同步会串号） | **A 为 P0 底线（D2-04 只要求诚实标记）；B 列 P1 可选**，若做必须带快照版本号 + 校验和，不同步则丢弃快照并标 `degraded=true` | 重启后必须"开箱即可召回"→ 升级为 P0 并强制 B，或改用 real 模式 Milvus |
| **D** | 内存超阈值处置 | 硬拒绝后续所有请求（503 全量） | **拒绝重量级入口（入库/向量化）+ 保持轻量入口（health/检索/问答）可用** | A 简单但把系统打成不可观测（健康检查也被 503）；B 保住可观测与问答可用，但需按入口分级判定 | **B** | 需要"内存压力时整体降级为只读"的强一致行为 |
| **E** | 置信度来源（无 LLM 场景） | 关键词命中强度归一（命中词数 / 关键词语义权重 + 兜底基线） | real 模式用 LLM Function Calling 的 logprob/自评分 | A 零依赖、确定性、可解释，但与真实语义置信度不完全等价；B 语义好但 memory 模式不可用且不确定 | **A 为基线（memory + real 共用打分骨架）**，real 模式可选叠加 B | 标注集显示"A 打分的路由准确率"低于关键词基线 → 回退纯规则 + 阈值 |
| **F** | 评测语料来源 | 用仓库现有文档（README/PRD 等）当语料 | **专门构建样例语料 `eval/corpus/`（含 1 份含表格 PDF、1 份跨文档主题集）+ 自建 200 条标注** | A 省事但文档本身是"关于系统"的元文本，问题不自然、表格题无法构造；B 可控可复现，代价是要造语料 | **B**，并在报告标注"语料为样例/合成，指标不代表生产" | 提供真实企业语料 + 人工标注 → 整体替换 |

---

## 5. 配置项清单（新增环境变量）

| 变量 | 默认值 | 取值域 | 作用 | 缺失/非法时行为 |
|---|---|---|---|---|
| `BATCH_PAGES` | `50` | 正整数，1–500 | PDF 每批解析页数 | 缺失用默认；≤0 或非数字 → 用默认并 warn |
| `MAX_CONCURRENT_EMBED` | `2` | 正整数，1–16 | 向量化并发信号量上限 | 同上（0 → 视为 1） |
| `EMBED_QUEUE_TIMEOUT_S` | `30` | 正整数 | 等待信号量的最长排队时间 | 超时 → 503 `DEP_UNAVAILABLE`，记 `errorCode` |
| `INTENT_CONFIDENCE_THRESHOLD` | `0.55` | 0–1 浮点 | 低于此值路由回落知识检索 | 非法 → 用默认 |
| `MEMORY_LIMIT_MB` | `1024` | 正整数（MB） | 进程内存软阈值 | 缺失 → 默认；`0` → 关闭监控（`status="DISABLED"`） |
| `MEMORY_CHECK_ENABLED` | `true` | bool | 是否做内存检查 | 缺失 → 开启 |
| `OCR_ENABLED` | `auto` | `auto`/`true`/`false` | OCR 开关；`auto` = 探测到 pytesseract+tesseract 才启用 | 非法 → 视为 `false` 并 warn |
| `OCR_LANG` | `chi_sim+eng` | tesseract 语言串 | OCR 语言 | 非法语言 → 该页计入 `skippedPages`，不阻断 |
| `PDF_PARSER` | `auto` | `auto`/`pdfplumber`/`pypdf` | PDF 引擎选择；`auto` = pdfplumber 优先回退 | 指定引擎缺失 → 回退另一引擎并 `engine` 字段如实报告 |
| `PDF_TABLE_EXTRACT` | `true` | bool | 是否抽取表格 | 关闭 → `parserInfo.tableCount=0`，纯正文路径 |
| `WATCHDOG_ENABLED` | `false` | bool | 进程级 watchdog | 开启但 psutil 缺失 → 自禁用并记录，不阻断启动 |
| `WATCHDOG_INTERVAL_S` | `10` | 正整数 | 探活间隔 | 非法 → 用默认 |
| `EVAL_DATASET_PATH` | `eval/dataset.jsonl` | 路径 | 标注集位置 | 缺失 → 脚本**退出码 2** + 明确报错，**不得生成空报告** |
| `EVAL_CORPUS_DIR` | `eval/corpus` | 路径 | 评测语料目录（入库源） | 缺失 → 退出码 2 |
| `EVAL_REPORT_DIR` | `eval/reports` | 路径 | 报告输出目录 | 不存在则创建 |
| `EVAL_TOP_K` | `3` | 1–20 | Top-K 命中的 K 值 | 非法 → 用默认 |
| `EVAL_TOKEN_SAMPLE_SIZE` | `50` | 正整数 | token 对比样本量 | 标注集不足时取实际值并如实报告 |

> 部署层（非环境变量）：`docker-compose.yml` 中 `kb-agent`、`kb-gateway` 新增 `restart: unless-stopped`；`kb-gateway` 新增 `healthcheck`（探 `/health`）。

---

## 6. 输入校验与异常补充

### 6.1 异常/失败模式穷举（新增维度）

| # | 场景 | 触发条件 | 处置档位 | 输出/标记 | 可判定断言 |
|---|---|---|---|---|---|
| E1 | **OCR 缺失** | 扫描件 + 无 pytesseract/tesseract 或 `OCR_ENABLED=false` | 放行+标记 | 200，`ocr=false`，无文字层页计入 `skippedPages` | 状态 200 且 `parserInfo.ocr==false` 且 `skippedPages>0` |
| E2 | OCR 单页失败 | tesseract 报错/语言缺失 | 放行+标记 | 该页计入 `skippedPages`，其余页入库 | 200 且 `chunkCount>0` |
| E3 | **pdfplumber 缺失** | import 失败 | 回退 | 200，`engine="pypdf"` | 200 且 `engine` 精确匹配 |
| E4 | **两个 PDF 引擎均缺** | 皆 import 失败 | 拒绝 | **400 `UNSUPPORTED_FORMAT`** | `code` 精确匹配，非 500 |
| E5 | PDF 损坏/加密 | 解析抛异常 | 拒绝 | 400 `INVALID_PARAM`（"PDF 解析失败"），不暴露堆栈 | 400 且 message 不含 `Traceback` |
| E6 | 表格行列错位 | 行长度 ≠ 表头列数 | 放行+标记 | 按表头列宽对齐（短行补空、超长并入末列），`tableAligned=false` | 该表所有行 chunk 的 `locator.col` 范围一致；`tableAligned==false` |
| E7 | **分批部分成功** | 某批抛异常 | 放行+标记+汇总 | 200，`partial=true`，`failedBatches=n`，失败批原因入 `results[]` | 成功批 chunkCount>0 且可检索 |
| E8 | 分批全失败 | 所有批失败 | 拒绝 | 400 `INVALID_PARAM`（无可用内容） | 400，非 500 |
| E9 | **并发超限排队** | 并发请求 > `MAX_CONCURRENT_EMBED` | 排队 | 等待至多 `EMBED_QUEUE_TIMEOUT_S`；超时 → 503 `DEP_UNAVAILABLE` + `retryAfterMs` | 未超时请求 200；超时请求 503 且带排队耗时字段 |
| E10 | **内存超阈值** | 当前使用 > `MEMORY_LIMIT_MB` | 拒绝重量级入口 | 入库/向量化 503 `DEP_UNAVAILABLE`；`/health` 标 `memory.status="DOWN"`；问答/检索/health 仍可用 | 进程存活（`/health` 仍 200）；503 响应含 `memoryMb`、`limitMb` |
| E11 | psutil 缺失 | import 失败 | 放行+标记 | `/health` `memory.monitor="unavailable"` | 不阻断、不误报 DOWN |
| E12 | 重启后向量为空 | 进程重启（memory 模式） | 放行+标记 | 问答 200，`citationIds=[]` 时 **`degraded=true`** 或 `noHits=true` | 不得出现 `degraded=false` + 空 citationIds |
| E13 | 工具失败 → reroute 成功 | 注入工具故障 | 放行（降级自救） | `route=retrieve`、`degraded=false`、`rerouteCount=1` | 见 D3-02 ① |
| E14 | 工具 + 检索均失败 | 双重注入 | 降级 | `degraded=true`、`errorCode=DEP_UNAVAILABLE`、`totalAttempts≤4` | 见 D3-02 ②③ |
| E15 | **评测集缺失/格式错** | 文件不存在 / JSONL 解析失败 / 缺必填字段 | 拒绝执行 | 退出码 2，stderr 明确缺失字段与行号 | 退出码 ==2；**不生成** report 文件 |
| E16 | 评测集条数不足 | <200 或某类 <40 | 放行+标记 | 照常评测，报告显著标注 `样本量不足(N=xx)` | 报告含 `sampleSizeAdequate=false` |
| E17 | 评测中某题检索异常 | 单题异常 | 放行+标记 | 该题计为未命中并记录 `error`，不中断整体 | 报告 `errored=1` 且 N 不变 |

### 6.2 响应契约增量（只增字段，不改/不删既有字段）

| 接口 | 新增字段 | 说明 |
|---|---|---|
| I2 入库 | `parserInfo{format, engine, ocr, pagesProcessed, batches, failedBatches, tableCount, tableAligned, skippedPages, partial}` | 解析可观测性；`partial` 与既有 `results[]` 并存 |
| I4 / I3 chunk | `locator.table`、`locator.row`、`locator.col`（可空）、`locator.ocr`（bool） | **向后兼容**：非表格 chunk 这些字段为 `null`/`false`；`Locator.from_dict` 必须能容忍缺失 |
| I5 Agent | `intentConfidence`、`routingDecision`、`rerouteCount`、`totalAttempts` | `retryCount` 语义不变 |
| I7 健康 | `details.memory{mB, limitMb, status, monitor}`、`details.parser{pdfEngine, ocr}` | 既有 `status`/`details.kbAgent` 不变 |
| I1 done | `noHits`（bool，可选） | 与 `degraded` 配合表达"无检索依据" |
| — | `/internal/metrics` 或日志字段 `embedConcurrencyPeak` | 供 D2-01 可观测（轻量优先，不引入 Prometheus） |

---

## 7. 交付边界（In / Out）

### In（本次要做）

1. PDF 双引擎策略（pdfplumber 优先 / pypdf 回退 / 双缺拒绝）+ 真实页码保真。
2. 可选 OCR 适配器（探测式启用、逐页降级与标注）——**能力接入 + 诚实标注**为交付项。
3. 表格抽取 + 行列拼接 + `page/table/row` locator + 列对齐容错。
4. 每 50 页分批解析 + 部分成功语义。
5. chunkId 全局唯一（既存缺陷修复，D1-06）。
6. 向量化并发信号量（默认 2）+ 排队超时。
7. 内存监控（psutil 可选）+ 阈值分级处置。
8. compose `restart` 策略 + 网关健康检查 + （可选）进程 watchdog。
9. 意图路由置信度 + 低置信回落 + 失败 reroute 回检索。
10. 200 条样例标注集 + 评测脚本 + token 对比脚本 + 指标报告。
11. 既有 42 用例 `tests/` 全绿（替换/扩充用例不算违反，删除既有断言算违反）。

### Out（本次不做，需明示）

| # | 不做 | 理由/替代 |
|---|---|---|
| O1 | **OCR 识别精度承诺**（不保证扫描件文字准确率） | 依赖 tesseract 版本/语言包/图像质量；只保证"能接入 + 能降级 + 标注真实状态" |
| O2 | 真实企业语料与真实业务标注 | 无数据源；用样例/合成语料，报告如实标注（决策 F） |
| O3 | 生产级指标复现（真实 LLM/Milvus 下的 88%/92%） | 无凭据无依赖；memory 模式数值不代表 real 模式（§9） |
| O4 | 真实 OOM 诱发演练（真把容器打爆） | 以"阈值触发 + 进程存活"替代；真实 OOM 需专用压测环境 |
| O5 | 复杂版面解析（多栏、跨页合并表、嵌套表、图表 caption 关联） | 超出 pdfplumber 开箱能力；列为后续迭代 |
| O6 | 向量快照持久化 | P1 可选（决策 C）；本轮只保证 D2-04 的诚实标记 |
| O7 | Prometheus/Grafana 接入、K8s 编排、多副本 | v1 已列 P2/Out，本轮不捡 |
| O8 | 前端 UI 化的评测看板 | 只交付脚本 + md/json 报告 |
| O9 | 修改 v1 既有响应字段语义（含 `retryCount`） | 增量只加字段；破坏性变更需单独评审 |

---

## 8. 待确认问题（均有默认假设，不阻塞）

| # | 问题 | 默认假设（可继续执行） | 撤销条件 |
|---|---|---|---|
| Q1 | OCR 是否默认开启 | `OCR_ENABLED=auto`：探测到才启用，默认不做 OCR | 合规/性能要求"默认绝不做 OCR" → 改 `false` |
| Q2 | 表格行是否单独成 chunk（行粒度 vs 表粒度） | **行粒度**（表头 + 该行拼接），保证"某行数值"可精确引用 | 表格题 Top-3 明显偏低 → 改"表粒度 + 行内偏移" |
| Q3 | 重启后是否必须恢复召回 | 不恢复，靠 `degraded=true` 诚实标记；快照列 P1 | 要求"重启即可召回" → 决策 C 升 P0 |
| Q4 | token 计数口径 | 沿用 v1 近似：中文 1 字符 ≈1 token，英文 4 字符 ≈1 token；报告中写明 | 指定 tiktoken/具体 tokenizer |
| Q5 | 200 条标注集由谁标注 | 由实现方按样例语料自建（问题从语料生成、答案关键词人工确认），报告标注"自建样例集" | 提供人工标注/真实提问日志 → 替换 |
| Q6 | 置信度打分权重 | 关键词命中强度归一（强信号词权重 0.9、弱/通用词 0.3、无命中基线 0.2）+ 阈值 0.55 | 标注集显示误拦强信号 → 重标定权重 |
| Q7 | 内存阈值默认 1024MB | 单机开发口径；容器部署建议按 limit 的 80% 配 | 给出目标环境资源规格 |
| Q8 | 是否允许修改既有测试文件 | 允许**新增**用例文件（如 `test_parser_enhance.py`），**不允许**删除/弱化既有 42 例断言 | 既有断言与新增语义冲突 → 提交冲突点评审 |
| Q9 | `intentConfidence` 是否对外（网关响应） | 仅内部接口 + Agent 响应暴露，网关透传但不新增 SSE 事件 | 需要前端展示 → 加入 `done` payload |

---

## 9. 局限与诚实声明（写进交付报告，不可删）

1. **OCR 只保证"能接入/能降级/状态真实"**，不对识别准确率做任何承诺；OCR 关闭时的扫描页内容将不可检索，报告中必须列出 `skippedPages` 总量。
2. **评测指标来自样例/合成语料 + 自建标注集**（决策 F、Q5）。它衡量"改动前后是否变好"，**不等于**生产环境真实准确率。
3. **memory 模式哈希向量无语义召回**：同义改写问题可能命中不到。若 Top-3 命中率低于 v1 G1 的 88%，如实报告并归因于此，**不通过调阈值/挑样本凑数**。
4. **token 降幅依赖分块与语料规模**：语料越小、命中段落越多，降幅越小；报告须给出语料总字符数，读者可判断代表性。
5. **重启自愈的验证层级有限**：测试环境 Docker daemon 可能不可用，compose 层只做 `config` 静态断言，运行时自愈以进程级注入验证（D2-03③、D2-05）。
6. **`retryCount` 语义保持不变**，新增行为由 `rerouteCount`/`totalAttempts` 表达；若下游有按 `retryCount==1` 判定"已降级"的逻辑，需改看 `degraded`。

---

## 10. 追溯矩阵（需求 → 验收 → 任务，任务号由架构师填）

| 需求 | 验收条目 | 依赖前置 | 关联既有代码（改动落点提示） | 任务（待填） |
|---|---|---|---|---|
| D1-01 | IG1 / D1-01①②③ | — | `parsing/parser.py:_parse_pdf` | T-xx |
| D1-02 | D1-02 | D1-01 | `parser.py:_to_documents`（page 固定 1） | T-xx |
| D1-03 | D1-03①②③ | D1-01 | 新增 OCR 适配器 + `parser.py` | T-xx |
| D1-04 | D1-04①②③ / E6 | D1-02, **D1-06** | `parser.py` + `core/models.py:Locator` | T-xx |
| D1-05 | IG2 / D1-05①②③ / E7, E8 | D1-01 | `parser.py:parse` + `api.py:_ingest_one` | T-xx |
| D1-06 | D1-06 | — | `parsing/chunker.py:chunk/chunk_many` | T-xx |
| D2-01 | IG3①/ D2-01①②③ / E9 | D1-05 | `api.py:121` + 并发控制 | T-xx |
| D2-02 | IG3②/ D2-02①②③ / E10, E11 | — | `api.py:health` + 新监控模块 | T-xx |
| D2-03 | IG4 / D2-03①②③ | — | `docker-compose.yml` | T-xx |
| D2-04 | D2-04 / E12 | D2-03 | `api.py:chat_stream` 标记逻辑 | T-xx |
| D2-05 | D2-05 | D2-02 | 可选 watchdog | T-xx |
| D3-01 | IG5 / D3-01①②③④ | — | `agent/graph.py:route` | T-xx |
| D3-02 | IG6 / D3-02①②③ / E13, E14 | D3-01 | `agent/graph.py:invoke`/`_fallback` | T-xx |
| D3-03 | IG0 / D3-03 | D3-01, D3-02 | `tests/test_agent.py` 回归 | T-xx |
| D4-01 | D4-01 | D1-06, D1-04 | 新增 `eval/dataset.jsonl` + `validate_dataset.py` | T-xx |
| D4-02 | IG7 / D4-02 | D4-01 | 新增 `eval/run_eval.py` | T-xx |
| D4-03 | D4-03 | D4-01 | 新增 `eval/run_token_compare.py` | T-xx |
| D4-04 | IG8 / D4-04 | D4-02, D4-03 | 报告模板 | T-xx |
| D4-05 | D4-05 | D4-02 | 确定性约束 | T-xx |
| IG0 | 全部 P0 | — | `tests/` 全量回归 | T-xx |
