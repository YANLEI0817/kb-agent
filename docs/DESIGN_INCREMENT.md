# 企业知识库智能问答 Agent 平台 — 增量设计文档（DESIGN_INCREMENT v1.1）

| 项 | 内容 |
|---|---|
| 文档版本 | v1.1（增量，对应 `docs/PRD_INCREMENT.md` v1.1） |
| 作者 | 高见远（Gao）· Architect |
| 上游输入 | `docs/PRD_INCREMENT.md`、`docs/DESIGN.md` v1.0、既有源码（已逐文件实读）、`docs/TEST_REPORT.md`（42/42） |
| 交付性质 | **增量**：只补 D1–D4 四组缺口，**不改/不删 v1 任何既有字段与语义** |
| 项目标识 | `enterprise_kb_agent`（沿用，不新建项目） |
| 语言 | 中文 |

> 本文是增量实施的**唯一依据**：§2 文件级变更清单 + §5 任务列表 + §8 兼容策略 三者必须同时满足。

---

## 0. 环境事实核对（实测，覆盖团队交底中的偏差）

| # | 项 | 实测结论 | 对设计的影响 |
|---|---|---|---|
| ENV1 | Python | 3.13.14（`python -V`；可执行文件路径含 3.13.12） | 依赖一律用下限约束，不用 `==` 钉死 |
| ENV2 | `pypdf` | **未安装**（`ModuleNotFoundError`） | 当前 PDF 入库必失败；D1-01 前置需 `pip install pypdf` |
| ENV3 | `pdfplumber` | **未安装** | 需安装（D1-01/D1-04 主引擎） |
| ENV4 | `psutil` | **已安装 7.2.2**（与交底"未装"不符） | 内存监控可用真实 psutil 路径；"psutil 缺失"降级路径改用**注入式**验证（§7 D2-02③） |
| ENV5 | `reportlab` / `pytesseract` | **均未安装** | reportlab 需安装（语料生成）；pytesseract 可选 |
| ENV6 | tesseract 二进制 | **系统无**（`where tesseract` 空） | OCR 只可能验证"降级/标注"路径（与 PRD O1 一致） |
| ENV7 | Docker CLI | 29.9.3 + Compose v5.7.1，`docker compose config` 可执行 | compose **静态断言可做**（D2-03①） |
| ENV8 | Docker daemon | **不可用**（npipe 连接失败） | 不做容器运行态验证；D2-03③/D2-05 用**进程级注入**替代 |
| ENV9 | Maven | **不可用**（`mvn: command not found`；`~/.m2` 有 232MB 旧仓库，`gateway/target/kb-gateway.jar` 为既有产物） | **决策 G（见 §1.2）**：Java 源码改动无法本地重建，本轮新增字段以 Python 内部契约为验收面 |
| ENV10 | 既有测试形态 | `tests/*` 全部经 Java 网关（8080）驱动 HTTP，harness 复用已存在的 jar | 42 例回归依赖旧 jar，不会被新字段破坏（Java 反序列化 `@JsonIgnoreProperties(ignoreUnknown=true)`） |

---

## 1. 增量实现方案（逐项对应 D1–D4）

### 1.1 核心难点与破解思路

| # | 难点 | 破解思路 | 对应需求 |
|---|---|---|---|
| N1 | **页码保真 + 引擎可切换**：v1 把页码编码进 offset 又在 `_to_documents` 写死 `page=1`（F2） | 引入**块结构体** `ParsedBlock(text, page, offset, paragraph, table, row, col, ocr)`，页码贯通到 `Locator`；PDF 走 `PdfEngine` 抽象，`pdfplumber → pypdf` 顺序回退，双缺抛 `UNSUPPORTED_FORMAT` | D1-01/02 |
| N2 | **表格结构化**：pypdf 无 `extract_tables` | 仅 pdfplumber 引擎实现 `extract_tables`；**行粒度**成块（表头 + 该行拼接），`locator{table,row,col}`；列数不齐按表头对齐（短行补空、超长并入末列）并置 `tableAligned=false` | D1-04 / E6 |
| N3 | **F12 chunkId 重复**：`Chunker.chunk()` 每 Document 内 `index` 归零 | `chunk()` 新增 `index_offset` 参数（默认 0，**单文档行为不变**）；`chunk_many()` 维护跨 Document 连续计数器 → `{docId}#c{NNNN}` 全文档唯一 | D1-06（P0 前置） |
| N4 | **分批与部分成功** | `BatchPlanner.plan(pageCount, batchPages)` 纯函数（`ceil(页数/BATCH_PAGES)`）+ 批级 `try/except` 累积 `failures[]`；`partial = failedBatches>0` | D1-05 / E7,E8 |
| N5 | **OCR 可选且诚实** | `OcrAdapter` 三重探测（`pytesseract` 可 import + `tesseract` 可执行 + `OCR_ENABLED` 判定）；单页失败计入 `skippedPages`，绝不阻断 | D1-03 / E1,E2 |
| N6 | **并发有界**：`embedding.embed` 同步全量调用（F6），且 `_ingest_one` 同步阻塞事件循环 → 并发天然串行 | `ConcurrencyGate`（`asyncio.Semaphore(limit)` + `wait_for(queue_timeout)`）+ `_ingest_one` 改 `async`、解析/向量化下放 `asyncio.to_thread` | D2-01 / E9 |
| N7 | **内存超限不静默崩溃** | `MemoryMonitor`（psutil 可选）+ **入口分级**：只拦重量级（ingest/embed），health/retrieve/chat 保持可用 | D2-02 / E10,E11（决策 D） |
| N8 | **重启后不静默冒充正常** | chat 结束事件：`citationIds` 为空 ⇒ `degraded=true` 且 `noHits=true`；`/health.vectorCount` 取真实 `size()` | D2-04 / E12 |
| N9 | **路由置信度与 reroute** | `IntentScorer` 复刻 v1 关键词优先级（保证 route 不变）+ 指数归一打分；`invoke` 增加 reroute 阶段，`totalAttempts ≤4` 硬上限 | D3-01/02/03（决策 E） |
| N10 | **评测可复现** | 固定 docId + 确定性 chunker/manifest ⇒ chunkId 稳定；`run_eval` 内 `(score desc, chunkId asc)` 稳定 tie-break | D4-01..05（决策 F） |

### 1.2 关键取舍（本轮新增决策，均已采纳，不需再问）

| # | 决策点 | 候选 | 采纳 | 理由 / 撤销条件 |
|---|---|---|---|---|
| **G** | **Java 网关是否在本轮改代码** | A：Java 侧补 `parserInfo`/`intentConfidence`/`details.memory` 透传；B：Java 源码零改动 | **B 为主 + Java 源码增量改动列为 P1 附加** | ENV9 无 Maven、ENV8 无 daemon ⇒ jar 无法重建，改了也上不了生产、还会让源码与产物不一致。**P0 验收面改为 Python `/internal/*`**（PRD D3-01① 本身即写 `/internal/agent/invoke`；D2-04 依赖的 `done.degraded` 由 Java 从 Python result payload 直读，**旧 jar 即可满足**）。撤销条件：提供可用 Maven/联网构建 → 恢复网关级断言 |
| H | 解析中间结构 | A：沿用 `(text, offset, paragraph)` 元组；B：`ParsedBlock` dataclass | **B** | 表格/OCR/页码三类新属性塞不进 3 元组；`ParsedBlock` 可单测、可回放。撤销条件：无 |
| I | 表格成块粒度 | A：表粒度整表一块；B：行粒度（表头+该行） | **B（PRD Q2 默认）** | "某行数值"可被精确引用；列数由 `locator.col` 一致化便于 E6 断言。撤销条件：表格题 Top-3 明显偏低 → 改 A |
| J | 置信度打分归一 | A：命中词数/总词数；B：`0.20 + 0.80·(1-e^-Σw)`，封顶 0.98 | **B（PRD Q6 权重 + 上限 0.98）** | A 在小词典下强信号也难超 0.55；B 有上限 **0.98 < 0.99**，保证 `THRESHOLD=0.99` 时强信号必然回落（D3-01④ 可判定）。撤销条件：标注集显示强信号被误拦 |
| K | 故障注入方式 | A：单测 monkeypatch；B：`/internal/agent/invoke` 增可选 `faultInject` | **B（默认启用，白名单限制）** | 端到端可判定（IG6）；仅允许 `{ticket_create, db_query, knowledge_retrieve}` 三个工具名，日志必记 `faultInject=true`；`AGENT_FAULT_INJECTION_ENABLED=false` 可关闭。撤销条件：生产合规要求默认关 |
| L | 评测入库通道 | A：Java 网关（需 jar 重建）；B：Python `/internal/ingest`（带 `X-Internal-Token`） | **B** | 与决策 G 一致，且评测脚本不依赖 Java；网关路径仍被 42 例覆盖。撤销条件：提供可重建 jar |
| M | `locator.col` 语义 | A：本行列号数组；B：本行覆盖列数（=表头列数） | **B（`int`）** | E6 断言"所有行 `col` 范围一致"直接可比；JSON 简洁。撤销条件：需要单元格级定位 → 改 A |

### 1.3 分层归属（沿用 v1 Hexagonal，不新增层）

```
api.py (I2/I3/I4/I5/I7)
  ├─ parsing/: parser.py → pdf_engines.py / batcher.py / ocr.py   (只依赖标准库 + 惰性可选库)
  ├─ core/:    concurrency.py  monitor.py  watchdog.py            (纯标准库 / psutil 可选)
  ├─ agent/:   graph.py → scoring.py                              (不 import 可选库)
  └─ rag/:     pipeline.py（仅加稳定排序）
eval/ 独立于服务进程，只经 HTTP 契约交互
```

**硬约束**：`pdf_engines.py` 与 `ocr.py` 是**唯一**允许 `import pdfplumber / pypdf / pytesseract` 的位置（沿用 DESIGN §7.3 惰性导入规则，`try/except ImportError` 必须回退而非抛出，唯一例外是双引擎全缺 → `UNSUPPORTED_FORMAT`）。

---

## 2. 文件级变更清单

> 路径相对 `E:/实习/`。**【新】= 新增文件；【改】= 修改既有文件**；`[T-Ixx]` 为所属任务。

### 2.1 新增文件（13 + 2 目录）

| # | 路径 | 一句话职责 | 任务 | 优先级 |
|---|---|---|---|---|
| 1 | `agent/app/parsing/pdf_engines.py` | PDF 引擎抽象：`PdfPlumberEngine`/`PypdfEngine` + 能力探测 + 页文本/页表格/页数 | T-I02 | P0 |
| 2 | `agent/app/parsing/batcher.py` | `BatchPlanner.plan()` 纯函数分批 + `BatchOutcome` 部分成功累积 | T-I02 | P0 |
| 3 | `agent/app/parsing/ocr.py` | OCR 可选适配器：三重探测、逐页识别、失败标记 | T-I02 | P1 |
| 4 | `agent/app/core/concurrency.py` | `ConcurrencyGate`：异步信号量 + 排队超时 + `peak/current/timeouts` 统计 | T-I03 | P0 |
| 5 | `agent/app/core/monitor.py` | `MemoryMonitor`：psutil 可选、阈值判定、重量级入口守卫 | T-I03 | P0 |
| 6 | `agent/app/core/watchdog.py` | P1 进程 watchdog 监督器（`python -m app.core.watchdog`） | T-I03 | P1 |
| 7 | `agent/app/agent/scoring.py` | `IntentScorer`：三意图关键词权重打分 + 置信度 + routingDecision | T-I04 | P0 |
| 8 | `eval/common.py` | 评测共享：内部 HTTP 客户端、token 估算、语料/manifest/标注加载、报告写出 | T-I05 | P0 |
| 9 | `eval/make_dataset.py` | 生成样例语料（reportlab 优先/手写最小 PDF 兜底）+ `corpus_manifest.json` + `dataset.jsonl`（≥200 条） | T-I05 | P0 |
| 10 | `eval/validate_dataset.py` | 标注集校验（字段/分布/条数/chunkId 可解析），退出码 0/2 | T-I05 | P0 |
| 11 | `eval/run_eval.py` | 入库→逐题检索→Top-3/引用准确率/跨文档→`reports/report.{json,md}` | T-I05 | P0 |
| 12 | `eval/run_token_compare.py` | 50 问 vs 全文基线 token 对比 → `token_compare.{json,md}` | T-I05 | P0 |
| 13 | `eval/reports/.gitkeep` | 报告输出目录占位 | T-I05 | — |
| 14 | `eval/corpus/`（目录，产物） | 语料产物：`hr_handbook.md`、`travel_policy.txt`、`table_policy.pdf`、`it_ops.md`、`safety_rules.md`、`pages_120.pdf` | T-I05 | P0 |
| 15 | `docs/sequence-diagram-increment.mermaid`、`docs/class-diagram-increment.mermaid` | 本文 §3/§4 图的外部副本（不覆盖 v1 同名文件） | T-I01 | — |

> 测试文件由 QA（任务 #4）新建，**不放工程师任务**：`tests/test_parser_enhance.py`、`tests/test_resource_guard.py`、`tests/test_agent_routing.py`、`tests/test_eval_pipeline.py`（见 §8.3）。

### 2.2 修改文件（9 Python + 3 配置/编排 + 3 Java-P1）

| # | 路径 | 一句话改动职责 | 任务 | 优先级 |
|---|---|---|---|---|
| 1 | `agent/app/config.py` | 新增 17 项配置（§2.3）+ `_env_bool` + 非法值告警回退 + `LOG_FIELDS` 增量 | T-I01 | P0 |
| 2 | `agent/app/core/models.py` | `Locator` 扩 4 字段（`from_dict` 容错）、`ParserInfo`、`AgentResult/AgentState` 增量、`RagResult.no_hits` | T-I01 | P0 |
| 3 | `agent/app/schemas.py` | `AgentInvokeRequest.faultInject`、`HealthView` 增 `memory/parser/embed` 子结构 | T-I01 | P0 |
| 4 | `agent/app/main.py` | lifespan 装配 `ConcurrencyGate`/`MemoryMonitor` 并挂到 `app.state`（不改装配顺序语义） | T-I01 | P0 |
| 5 | `agent/requirements.txt` | 增量依赖声明（§6） | T-I01 | P0 |
| 6 | `.env.example` | 17 项新环境变量样例与注释 | T-I01 | P0 |
| 7 | `docker-compose.yml` | `kb-agent`/`kb-gateway` 加 `restart: unless-stopped`；`kb-gateway` 加 `healthcheck`（探 `/health`）；补新 env 透传 | T-I01 | P0 |
| 8 | `agent/app/parsing/parser.py` | PDF 走引擎+分批+OCR；页码贯通；表格行块；`parse_document()` 返回 `ParserInfo`；TXT/MD/DOCX 输出**逐字不变** | T-I02 | P0 |
| 9 | `agent/app/parsing/chunker.py` | F12 修复：`chunk(document, size, overlap, index_offset=0)`、`chunk_many` 连续计数 | T-I02 | P0 |
| 10 | `agent/app/api.py` | `_ingest_one` 改 `async` + 闸门 + 内存守卫 + `parserInfo`；`/health` 加 `details.{memory,parser,embed}`；chat 加 `noHits/degraded`；agent 传 `faultInject` + 新字段日志 | T-I03（+T-I04 的 `/agent/invoke` 段） | P0 |
| 11 | `agent/app/rag/pipeline.py` | `retrieve()` 加稳定 tie-break `(score desc, chunkId asc)` | T-I04 | P0 |
| 12 | `agent/app/agent/graph.py` | 置信度路由 + `routingDecision` + reroute 阶段 + `totalAttempts` 上限；`retryCount` 语义不变 | T-I04 | P0 |
| 13 | `gateway/.../dto/DocumentDtos.java` | `IngestResponse` 增 `Map<String,Object> parserInfo`（纯追加） | T-I01 | **P1** |
| 14 | `gateway/.../dto/AgentDtos.java` | `AgentInvokeResponse` 增 4 字段；`HealthView` 换 `Map` 宽容 | T-I01 | **P1** |
| 15 | `gateway/.../controller/ResourceController.java` | `/health` 合并 Python `details.memory/parser`（`reachable=false` 时降级为仅 `kbAgent`） | T-I01 | **P1** |

> **P1 说明（决策 G）**：13–15 只做源码级追加，**不参与本轮 P0 判定**；若后续 ENV9 解除（有 Maven），`mvn -f gateway/pom.xml -q -DskipTests package` 重建后即可启用网关断言，无需改 Python。

### 2.3 配置项落地位置对照（PRD §5 全 17 项）

| 变量 | `Settings` 字段 | 默认 | 校验/回退 | 使用点 |
|---|---|---|---|---|
| `BATCH_PAGES` | `batch_pages` | 50 | `≤0/非数字` → 50 + warn | `batcher.plan` |
| `MAX_CONCURRENT_EMBED` | `max_concurrent_embed` | 2 | `0/负` → 1 | `concurrency.ConcurrencyGate` |
| `EMBED_QUEUE_TIMEOUT_S` | `embed_queue_timeout_s` | 30 | `≤0` → 30 | 同上 |
| `INTENT_CONFIDENCE_THRESHOLD` | `intent_confidence_threshold` | 0.55 | 非 `[0,1]` → 0.55 | `graph.invoke` |
| `MEMORY_LIMIT_MB` | `memory_limit_mb` | 1024 | `0` → 监控 DISABLED | `monitor.MemoryMonitor` |
| `MEMORY_CHECK_ENABLED` | `memory_check_enabled` | true | 非法 → true | 同上 |
| `OCR_ENABLED` | `ocr_enabled` | `auto` | 非法 → `false` + warn | `ocr.OcrAdapter` |
| `OCR_LANG` | `ocr_lang` | `chi_sim+eng` | 非法语言 → 该页 skipped | 同上 |
| `PDF_PARSER` | `pdf_parser` | `auto` | 指定引擎缺失 → 回退另一引擎 | `pdf_engines.resolve` |
| `PDF_TABLE_EXTRACT` | `pdf_table_extract` | true | 非法 → true | `parser._parse_pdf` |
| `WATCHDOG_ENABLED` | `watchdog_enabled` | false | 非法 → false | `watchdog` |
| `WATCHDOG_INTERVAL_S` | `watchdog_interval_s` | 10 | `≤0` → 10 | 同上 |
| `EVAL_DATASET_PATH` | `eval_dataset_path` | `eval/dataset.jsonl` | 缺失 → 脚本 exit 2 | eval 脚本 |
| `EVAL_CORPUS_DIR` | `eval_corpus_dir` | `eval/corpus` | 缺失 → exit 2 | eval 脚本 |
| `EVAL_REPORT_DIR` | `eval_report_dir` | `eval/reports` | 不存在 → 创建 | eval 脚本 |
| `EVAL_TOP_K` | `eval_top_k` | 3 | 非 1–20 → 3 | `run_eval` |
| `EVAL_TOKEN_SAMPLE_SIZE` | `eval_token_sample_size` | 50 | `≤0` → 50 | `run_token_compare` |
| （内部） | `agent_fault_injection_enabled` | true | — | `graph.invoke`（决策 K） |

---

## 3. 数据结构与接口

### 3.1 类图（Mermaid）

```mermaid
classDiagram
    class Locator {
        +int page
        +int offset
        +int paragraph
        +int start
        +int end
        +Optional~int~ table
        +Optional~int~ row
        +Optional~int~ col
        +bool ocr
        +to_dict() Dict
        +from_dict(data) Locator
    }
    class ParserInfo {
        +str format
        +str engine
        +bool ocr
        +int pages_processed
        +int batches
        +int failed_batches
        +int table_count
        +bool table_aligned
        +int skipped_pages
        +bool partial
        +int page_count
        +int batch_size
        +List failures
        +to_dict() Dict
    }
    class ParsedBlock {
        +str text
        +int page
        +int offset
        +int paragraph
        +Optional~int~ table
        +Optional~int~ row
        +Optional~int~ col
        +bool ocr
    }
    class Parser {
        -Settings settings
        -PdfEngineResolver resolver
        -BatchPlanner planner
        -OcrAdapter ocr
        +parse(data, filename, docId, meta) List~Document~
        +parse_document(data, filename, docId, meta) ParseOutcome
        +parse_text(text, docId, meta) List~Document~
        +describe() Dict
        -_parse_pdf(data, docId, info) List~ParsedBlock~
        -_to_documents(blocks, docId, source, title, meta) List~Document~
    }
    class ParseOutcome {
        +List documents
        +ParserInfo info
    }
    class PdfEngineResolver {
        +resolve(settings) List~PdfEngine~
        +availability() Dict
    }
    class PdfPlumberEngine {
        +name() str
        +page_count(data) int
        +page_texts(data, ranges) List
        +page_tables(data, ranges) List
    }
    class PypdfEngine {
        +name() str
        +page_count(data) int
        +page_texts(data, ranges) List
        +page_tables(data, ranges) List
    }
    class BatchPlanner {
        +plan(page_count, batch_pages) List~Tuple~
    }
    class OcrAdapter {
        -bool available
        +probe(settings) bool
        +enabled() bool
        +recognize(image_bytes, lang) str
        +status() Dict
    }
    class Chunker {
        +chunk(doc, size, overlap, index_offset) List~Chunk~
        +chunk_many(docs, size, overlap) List~Chunk~
    }
    class ConcurrencyGate {
        -Semaphore sem
        -int limit
        -float timeout_s
        +acquire() AsyncContextManager
        +snapshot() Dict
    }
    class MemoryMonitor {
        -object psutil
        +snapshot() MemorySnapshot
        +guard_heavy() void
        +status() str
    }
    class WatchdogSupervisor {
        +run() void
        -_spawn() Popen
        -_probe() bool
    }
    class IntentScorer {
        +score(question) IntentScore
        -_weights(question) Dict
    }
    class IntentScore {
        +str intent
        +float confidence
        +str routing_decision
        +List matched
    }
    class RuleGraphAgent {
        -IntentScorer scorer
        -float threshold
        +route(question) str
        +route_with_confidence(question) IntentScore
        +invoke(state) AgentResult
        -_attempt(tool_call, rounds) ToolResult
        -_reroute(state) AgentResult
        -_fallback(state, reason) AgentResult
    }
    class AgentResult {
        +str route
        +bool degraded
        +int retry_count
        +float intent_confidence
        +str routing_decision
        +int reroute_count
        +int total_attempts
        +to_dict() Dict
    }
    class EvalRunner {
        +ingest_corpus() void
        +evaluate(dataset, top_k) Report
        +write_report(report) void
    }
    class DatasetValidator {
        +validate(path) int
    }
    class TokenComparer {
        +compare(dataset, size) Report
    }

    Parser --> PdfEngineResolver
    Parser --> BatchPlanner
    Parser --> OcrAdapter
    Parser ..> ParsedBlock
    Parser ..> ParseOutcome
    ParseOutcome --> ParserInfo
    ParsedBlock --> Locator : 映射
    PdfEngineResolver --> PdfPlumberEngine
    PdfEngineResolver --> PypdfEngine
    Chunker ..> Locator
    RuleGraphAgent --> IntentScorer
    IntentScorer ..> IntentScore
    RuleGraphAgent ..> AgentResult
    EvalRunner ..> DatasetValidator
    TokenComparer ..> EvalRunner : 复用 common
```

### 3.2 `Locator` 扩展（**向后兼容**，P0）

| 字段 | 类型 | 默认 | 语义 | 非表格 chunk |
|---|---|---|---|---|
| `page` | int | 1 | **真实物理页码（1 起）**（D1-02 修复） | 同 v1 |
| `table` | int\|None | `None` | 页内表序号（1 起） | `None` |
| `row` | int\|None | `None` | 表内数据行号（1 起，**不含表头**） | `None` |
| `col` | int\|None | `None` | 本行覆盖列数（=表头列数，决策 M） | `None` |
| `ocr` | bool | `false` | 该块来自 OCR | `false` |

**`from_dict` 容错规则（必须实现，决定 SQLite 旧库能否读）**：

```python
def _opt_int(value):
    if value is None or value == "": return None
    try: return int(value)
    except (TypeError, ValueError): return None   # 非法值 → None，绝不抛
# table/row/col 用 _opt_int；ocr 用 bool(payload.get("ocr", False))
```

> 验收锚点（PRD §6.2）：非表格 chunk 的新字段为 `null`/`false`；`Locator.from_dict({})`、`Locator.from_dict({"page":2})`、`Locator.from_dict({"table":"x"})` 均不得抛异常。

### 3.3 `ParserInfo`（响应契约增量，P0）

`to_dict()` 输出 **camelCase**，与 PRD §6.2 字段名逐字一致：

| JSON 字段 | 来源 | 含义 |
|---|---|---|
| `format` | 扩展名 | `pdf` / `txt` / `md` / `docx` |
| `engine` | 引擎 | `pdfplumber` / `pypdf` / `plain` / `docx` |
| `ocr` | OCR 是否**实际生效** | 任一块 `ocr=true` 才为 true |
| `pagesProcessed` | 成功解析页数 | 120 页健康样本 = 120 |
| `batches` | 计划批数 | `ceil(pageCount/BATCH_PAGES)`；非 PDF = 1 |
| `failedBatches` | 失败批数 | E7 断言 ≥1 |
| `tableCount` | 抽取到的表格数 | `PDF_TABLE_EXTRACT=false` ⇒ 0 |
| `tableAligned` | 所有表列数一致 | E6 断言 `false` |
| `skippedPages` | 无文字层且未 OCR 的页数 | E1/E2 断言 >0 |
| `partial` | `failedBatches>0` | E7 断言 true |
| `pageCount` / `batchSize` / `failures[]` | 附加上下文 | `failures[{batch,page,reason}]`，reason 不含堆栈 |

### 3.4 `AgentResult` / `AgentState` 增量（P0，`retryCount` 语义不变）

| 对象 | 新增字段 | 语义 |
|---|---|---|
| `AgentResult` | `intent_confidence: float` | `[0,1]`，4 位小数（`clamp_score` 复用） |
| | `routing_decision: str` | `"tool"` / `"fallback_to_retrieve"` |
| | `reroute_count: int` | 工具→检索的改道次数，**≤1** |
| | `total_attempts: int` | 实际工具/检索调用总次数，**硬上限 4** |
| `AgentState` | `reroute_count` / `total_attempts` / `intent_confidence` / `routing_decision` / `fault_inject: List[str]` | 状态机共享；`fault_inject` 只由 `/internal/agent/invoke` 可选注入 |
| `RagResult` | `no_hits: bool` | `to_dict()` → `noHits` |

**`retryCount` 口径（写死，禁止改动）**：`retryCount` = **首个工具**的重试次数，上限 `AGENT_MAX_RETRIES=1`；reroute 产生的第二次工具调用**不计入** `retryCount`，只累加 `reroute_count` 与 `total_attempts`（PRD §3.3 口径澄清 / O9）。

### 3.5 `/internal/health` 增量（只加，不改既有顶层键）

```json
{
  "code": "OK", "message": "ok", "status": "UP", "mode": "memory",
  "data": {
    "status": "UP", "mode": "memory",
    "providers": { "...": "保持 v1" },
    "adapters": { "vector_store": "MemoryVectorStore", "llm": "MockLLM", "...": "保持 v1" },
    "vectorCount": 0, "toolCount": 4, "timestamp": "2026-...",
    "details": {
      "memory": {"mB": 123.4, "limitMb": 1024, "status": "UP", "monitor": "psutil", "percent": 12.1},
      "parser": {"pdfEngine": "pdfplumber", "ocr": "auto:unavailable", "tableExtract": true, "batchPages": 50},
      "embed":  {"maxConcurrent": 2, "current": 0, "peak": 2, "queueTimeouts": 0}
    }
  }
}
```

`memory.status ∈ {UP, DOWN, DISABLED}`；`memory.monitor ∈ {psutil, unavailable}`。**`status` 与 `memory.status` 互不影响**：内存 DOWN 时 `/internal/health` 仍 200（决策 D，E10）。

### 3.6 入库响应增量（P0）

`/internal/ingest` 的 `data` 追加 `parserInfo`（顶层取 `results[0].parserInfo`，与 v1 `docId/chunkCount/duplicate` 取首项语义一致）；`results[]` 每项追加自己的 `parserInfo`。既有键一个不删。

### 3.7 错误与标记（新增维度落点）

| 场景 | 输出 | 断言 |
|---|---|---|
| 双 PDF 引擎皆缺 | `400 UNSUPPORTED_FORMAT` | `code` 精确匹配，非 500（E4） |
| PDF 损坏/加密 | `400 INVALID_PARAM`（message 不含 `Traceback`） | E5 |
| 全批失败 / 无可用内容 | `400 INVALID_PARAM` | E8 |
| 排队超时 | `503 DEP_UNAVAILABLE` + `data{queueWaitMs, retryAfterMs}` | E9 |
| 内存超阈值 | `503 DEP_UNAVAILABLE` + `data{memoryMb, limitMb, retryAfterMs}` | E10 |
| 空引用作答 | `result.degraded=true` + `result.noHits=true` | E12 / D2-04 |

---

## 4. 程序调用流程（时序图）

### 4.1 50 页分批解析 + 部分成功（D1-05 / E7 / E8）

```mermaid
sequenceDiagram
    autonumber
    participant API as api.ingest
    participant P as Parser
    participant R as PdfEngineResolver
    participant B as BatchPlanner
    participant E as PdfPlumberEngine
    participant O as OcrAdapter
    participant C as Chunker

    API->>P: parse_document(bytes, "manual.pdf", docId)
    P->>R: resolve(settings)
    R-->>P: [pdfplumber, pypdf] + availability
    P->>E: page_count(bytes)
    E-->>P: 120
    P->>B: plan(120, BATCH_PAGES=50)
    B-->>P: [(1,50),(51,100),(101,120)]
    loop 每批（3 次）
        P->>E: page_texts(bytes, range) + page_tables(bytes, range)
        alt 批内某页抛异常（畸形页）
            E-->>P: PageError(page=n)
            P->>P: failed_batches+=1，failures.append({batch,page,reason})
        else 正常
            E-->>P: blocks + tables
            opt 页文本为空 且 OcrAdapter.enabled()
                P->>O: recognize(page_image, OCR_LANG)
                O-->>P: text / 失败(计入 skippedPages)
            end
        end
    end
    P->>P: partial = failed_batches>0
    P-->>API: ParseOutcome(documents, ParserInfo(batches=3, pagesProcessed=120, partial))
    API->>C: chunk_many(documents, 512, 64)
    C-->>API: chunks（chunkId 跨段落连续唯一）
    Note over API: 全部批失败 → 400 INVALID_PARAM（非 500）<br/>部分失败 → 200 + partial=true + failedBatches=n
```

### 4.2 并发信号量排队（D2-01 / E9）

```mermaid
sequenceDiagram
    autonumber
    participant C1 as 并发请求 A
    participant C2 as 并发请求 B
    participant C3 as 并发请求 C
    participant API as api.ingest (async)
    participant G as ConcurrencyGate(limit=2, timeout=30s)
    participant T as to_thread(embedding.embed)
    participant H as /internal/health

    C1->>API: POST /internal/ingest
    C2->>API: POST /internal/ingest
    C3->>API: POST /internal/ingest
    API->>G: await acquire() ×3
    G-->>API: A 获得（current=1, peak=1）
    G-->>API: B 获得（current=2, peak=2）
    Note over G: C 进入等待队列
    API->>T: A: await to_thread(embed)
    API->>T: B: await to_thread(embed)
    T-->>API: A 完成 → release（current=1）
    G-->>API: C 获得（current=2, peak 保持 2）
    T-->>API: C 完成 → release（current=0）
    alt 等待超过 EMBED_QUEUE_TIMEOUT_S
        G-->>API: TimeoutError → queueTimeouts+=1
        API-->>C1: 503 DEP_UNAVAILABLE(data.queueWaitMs, retryAfterMs)
    else 未超时
        API-->>C2: 200 + chunkCount + parserInfo
    end
    H->>G: snapshot()
    G-->>H: {maxConcurrent:2, current:0, peak:2, queueTimeouts:0}
```

### 4.3 内存超阈值分级拒绝（D2-02 / E10 / E11）

```mermaid
sequenceDiagram
    autonumber
    participant U as 管理员
    participant API as api.ingest
    participant M as MemoryMonitor
    participant PS as psutil(可选)
    participant H as /internal/health
    participant CH as api.chat_stream

    API->>M: guard_heavy()
    M->>PS: virtual_memory().rss / 进程内存
    alt psutil 缺失
        PS-->>M: ImportError
        M->>M: monitor="unavailable", status=UP（不误报）
        M-->>API: 放行（不阻断，E11）
    else used > MEMORY_LIMIT_MB
        M-->>API: raise ApiError(DEP_UNAVAILABLE, 503, data{memoryMb,limitMb,retryAfterMs})
        API-->>U: 503 拒绝重量级入口（进程存活）
    else 正常
        M-->>API: 放行
    end
    H->>M: snapshot()
    M-->>H: {mB, limitMb, status:"DOWN"/"UP"/"DISABLED", monitor}
    Note over H: 内存 DOWN 时 /internal/health 仍 200（决策 D）<br/>chat/stream、retrieve 不经过 guard_heavy
    CH->>CH: 检索/生成照常（轻量入口不受限）
```

### 4.4 Agent 失败 → 重试 1 → reroute 检索 → 再失败兜底（D3-02 / E13 / E14）

```mermaid
sequenceDiagram
    autonumber
    participant API as /internal/agent/invoke
    participant G as RuleGraphAgent
    participant S as IntentScorer
    participant X as ToolExecutor
    participant T1 as ticket_create
    participant T2 as knowledge_retrieve

    API->>S: score(question)
    S-->>API: IntentScore(ticket_create, 0.87, "tool")
    API->>G: invoke(state{fault_inject})
    G->>G: attempts=0, reroute=0
    G->>X: call(ticket_create) → 注入失败
    X-->>G: ToolResult(ok=false)
    G->>G: retryCount=1（首工具重试 1 次）
    G->>X: 重试 ticket_create → 仍失败
    X-->>G: ToolResult(ok=false)
    Note over G: 失败且 route != retrieve ⇒ 触发 reroute（rerouteCount=1）
    G->>X: call(knowledge_retrieve) → 成功（fault_inject 未含检索）
    X->>T2: pipeline.retrieve
    T2-->>X: hits
    X-->>G: ToolResult(ok=true, data=hits)
    G-->>API: AgentResult(route=retrieve, toolName=knowledge_retrieve, degraded=false, citationIds 非空, retryCount=1, rerouteCount=1, totalAttempts=3)

    rect rgb(255, 240, 240)
    Note over G,X: 组2：注入 ticket_create + knowledge_retrieve 双失败
    G->>X: knowledge_retrieve 重试仍失败
    X-->>G: ToolResult(ok=false)
    G->>G: totalAttempts==4（硬上限，不再重试）
    G-->>API: AgentResult(degraded=true, errorCode=DEP_UNAVAILABLE, retryCount=1, rerouteCount=1, totalAttempts=4)
    end
```

### 4.5 低置信度回落检索（D3-01 / PRD Q6）

```mermaid
sequenceDiagram
    autonumber
    participant API as /internal/agent/invoke
    participant S as IntentScorer
    participant G as RuleGraphAgent
    participant X as ToolExecutor

    API->>S: score("帮我看看这个")
    S->>S: 三类关键词均未命中 → raw=0
    S-->>API: IntentScore(intent="retrieve", confidence=0.2000, decision="fallback_to_retrieve")
    API->>G: invoke(state)
    G->>G: confidence(0.20) < INTENT_CONFIDENCE_THRESHOLD(0.55)
    G->>G: route="retrieve"，routingDecision="fallback_to_retrieve"
    G->>X: call(knowledge_retrieve)
    X-->>G: ToolResult(ok=true/所需)
    G-->>API: AgentResult(route=retrieve, intentConfidence=0.2000, routingDecision="fallback_to_retrieve")
    Note over S,G: 强信号 "提交工单报告系统故障" → confidence≈0.93 ≥0.55，route=ticket_create（与 v1 一致）<br/>INTENT_CONFIDENCE_THRESHOLD=0.99 → 强信号 confidence 封顶 0.98 < 0.99 ⇒ 全部回落 retrieve（决策 J）
```

### 4.6 重启后空引用诚实标记（D2-04 / E12）

```mermaid
sequenceDiagram
    autonumber
    participant GW as Java 网关（旧 jar）
    participant PY as /internal/chat/stream
    participant R as RagPipeline
    participant V as MemoryVectorStore（重启后空）

    GW->>PY: POST /internal/chat/stream
    PY->>R: retrieve(question, topK)
    R->>V: search(vector, topK*4)
    V-->>R: []（重启后向量已丢失）
    R-->>PY: []
    PY->>PY: citations=[] ⇒ no_hits=true, degraded=true
    PY->>R: stream_answer(question, [])（仍真流式）
    R-->>PY: token*
    PY-->>GW: SSE token* → result{degraded:true, noHits:true, citationIds:[]}
    GW-->>GW: done.degraded=true（Java 直读 Python degraded，无需重建 jar）
    Note over PY: /internal/health.vectorCount 取 vector_store.size() 真实值，不虚报
```

---

## 5. 有序任务列表（T-I01 … T-I05，5 个任务，硬上限内）

> 分组原则：按**功能模块**分组，单任务 ≥3 文件；T-I01 为基础设施；出口全部是可判定命令/断言，**不依赖 Maven/Docker daemon**。

### T-I01 — 增量基础设施与契约层（P0）
- **源文件（11）**：【改】`agent/app/config.py`、`agent/app/core/models.py`、`agent/app/schemas.py`、`agent/app/main.py`、`agent/requirements.txt`、`.env.example`、`docker-compose.yml`；【改·P1】`gateway/.../dto/DocumentDtos.java`、`gateway/.../dto/AgentDtos.java`、`gateway/.../controller/ResourceController.java`；【新】两份 `.mermaid` 副本
- **依赖**：无
- **实现要点**：17 项配置 + `_env_bool` + 非法值 warn 回退；`Locator` 扩 4 字段且 `from_dict` 用 `_opt_int` 容错；`ParserInfo`；`AgentResult/AgentState/RagResult` 增量；`LOG_FIELDS` 加 `intentConfidence/rerouteCount/totalAttempts/faultInject/embedConcurrencyPeak/memoryMb`；compose 加 `restart: unless-stopped` + 网关 `healthcheck`（`CMD-SHELL bash -c 'exec 3<>/dev/tcp/127.0.0.1/8080 && printf "GET /health HTTP/1.0\r\n\r\n" >&3 && head -n1 <&3 | grep -q 200'`，注释备选 `wget --spider`）
- **可判定出口**：
  1. `cd agent && python -c "from app.config import Settings;s=Settings.from_env();assert (s.batch_pages,s.max_concurrent_embed,s.embed_queue_timeout_s,s.intent_confidence_threshold,s.memory_limit_mb)==(50,2,30,0.55,1024);print('cfg-ok')"`
  2. `cd agent && python -c "from app.core.models import Locator,ParserInfo,AgentResult;assert Locator.from_dict({'page':2}).table is None;assert Locator.from_dict({'table':'x'}).table is None;assert ParserInfo().to_dict()['tableAligned'] is True;assert 'rerouteCount' in AgentResult().to_dict();print('models-ok')"`
  3. `docker compose -f docker-compose.yml config --format json | python -c "import json,sys;s=json.load(sys.stdin)['services'];assert s['kb-agent']['restart']=='unless-stopped' and s['kb-gateway']['restart']=='unless-stopped' and s['kb-gateway'].get('healthcheck');print('compose-ok')"`
  4. `python -m pip install -r agent/requirements.txt && python -c "import pdfplumber,pypdf,psutil,reportlab;print('deps-ok')"`
  5. `cd agent && python -c "import app.main;print('app-ok')"`
- **优先级**：P0（Java 三文件 P1）

### T-I02 — 解析层增强：引擎/页码/表格/OCR/分批/chunkId 唯一（P0）
- **源文件（5）**：【新】`parsing/pdf_engines.py`、`parsing/batcher.py`、`parsing/ocr.py`；【改】`parsing/parser.py`、`parsing/chunker.py`
- **依赖**：T-I01
- **实现要点**：
  - `PdfEngineResolver.resolve()`：`PDF_PARSER=auto` → `[pdfplumber, pypdf]` 逐个探测，缺失自动跳过；显式指定但缺失 → 回退另一引擎并如实报 `engine`；全缺 → `UnsupportedFormatError`（400）
  - `page_texts/page_tables` **按批内页范围**读取，禁止一次 `bytes → 全量 document`（改用 `pdfplumber.open(BytesIO)` 单次打开 + 逐页流转，避免全量文本驻留）
  - 表格行块文本模板：`"{col1表头} | {col2表头}\n{row1} | {row2}"`；行长度≠表头列数 → 短行补 `""`、超长并入末列，`table_aligned=false`
  - `Chunker.chunk_many` 用 `index_offset` 连续计数；`chunk()` 默认 0 ⇒ 单文档编号与 v1 完全一致
  - TXT/MD/DOCX 分支**不得修改**（含 `_split_paragraphs` 与 `meta` 透传）
- **可判定出口**（脚本级，不需服务）：
  1. 3 页 PDF（每页唯一 `PAGEnMARKER`）→ `parse_document()` 后含 marker 的 doc，`locator.page==n`，**3/3**
  2. 2×3 表格 PDF → 存在 `page=1, table=1, row∈{1,2}, col==3` 的块；文本含表头词与行内容；`tableCount==1`
  3. 120 页 PDF → `info.batches==3 && info.pagesProcessed==120 && 单批页数≤50` 且 `chunkCount>0`
  4. 3 段落 × >512 字符 → `chunk_many` 后 `len({c.chunk_id})==len(chunks)`
  5. 屏蔽 `pdfplumber`（`sys.modules['pdfplumber']=None`）→ `engine=="pypdf"`；再屏蔽 `pypdf` → 抛 `UNSUPPORTED_FORMAT`（code 精确）
  6. 回归：同一 TXT 样本 `Parser().parse_text()` 输出与改造前逐字一致（owner：QA 用 `test_documents` 覆盖）
- **优先级**：P0

### T-I03 — 资源健壮性：并发闸门 / 内存守卫 / 重启诚实标记 / watchdog（P0 + P1）
- **源文件（5）**：【新】`core/concurrency.py`、`core/monitor.py`、`core/watchdog.py`；【改】`api.py`（`_ingest_one`/`ingest`/`health`/`chat_stream` 段）、`main.py`（若 T-I01 未预留挂载点则同批补齐）
- **依赖**：T-I01（可并行于 T-I02）
- **实现要点**：
  - `_ingest_one` 改 `async`：解析/分块 `await asyncio.to_thread(...)`，向量化在闸门内 `await asyncio.to_thread(embedding.embed, texts)`；`finally` 必 release
  - `MemoryMonitor.guard_heavy()` 只挂在 `/internal/ingest` 入口（**不挂** health/retrieve/chat）
  - `health` 增 `details.{memory,parser,embed}`，`parser` 来自 `Parser.describe()`（引擎名 + OCR 状态）
  - `chat_stream`：`no_hits = len(citations)==0` → `degraded = no_hits`，result 加 `noHits`
  - watchdog：`WATCHDOG_ENABLED=false` 直接 `log("watchdog.disabled")` 退出（无子进程）；`true` 且 psutil 缺失 → 自禁用并记录 `monitor="unavailable"`，不阻断
- **可判定出口**：
  1. 起服务后 `GET /internal/health`（带 token）→ `details.memory.monitor=="psutil"` 且 `details.memory.status in {UP,DISABLED}`、`details.parser.pdfEngine` 非空、`details.embed.maxConcurrent==2`
  2. `MEMORY_LIMIT_MB=1` 重启 → `POST /internal/ingest` → **503 `DEP_UNAVAILABLE`** 且 `data.memoryMb/limitMb` 存在；同进程 `GET /internal/health` **仍 200** 且 `memory.status=="DOWN"`；`POST /internal/chat/stream` 仍 200
  3. 3 并发入库 → 全部 200 且 `details.embed.peak<=2`（`peak` 为进程 lifetime 最大值）；以 `MAX_CONCURRENT_EMBED=1` 重启后重复 → `peak==1`
  4. 重启（清空向量）后 `POST /internal/chat/stream` → 200、`citationIds==[]`、`degraded==true`、`noHits==true`；`health.vectorCount==0`
  5. `MEMORY_CHECK_ENABLED=false` 重启 → `details.memory.status=="DISABLED"`、`monitor=="unavailable"`，入库照常 200（模拟 E11）
  6. （P1）`WATCHDOG_ENABLED=true python -m app.core.watchdog` → kill 子进程 → 10s 内 `/internal/health` 恢复 200；`false` 时 `ps` 中无 watchdog 进程
- **优先级**：P0（watchdog 出口 6 为 P1）

### T-I04 — Agent 决策质量：置信度 / reroute / 故障注入（P0）
- **源文件（3）**：【新】`agent/scoring.py`；【改】`agent/graph.py`、`api.py`（`agent_invoke` 段）、`rag/pipeline.py`
- **依赖**：T-I01（与 T-I03 均可并行于 T-I02；两者都改 `api.py`，约定 T-I03 只动 ingest/health/chat 段、T-I04 只动 agent_invoke 段，或按序落地）
- **实现要点**：
  - `IntentScorer` 复刻 v1 优先级（ticket → retrieve_priority → db → 默认 retrieve），保证 D3-03 route 不变
  - 权重：强信号词 0.90 / 弱通用词 0.30 / 无命中 0.20；`conf = round(min(0.98, 0.20 + 0.80*(1-e^(-Σw))), 4)`
  - `conf < threshold` ⇒ `route="retrieve"`、`routing_decision="fallback_to_retrieve"`（**原始意图不执行**）
  - reroute：首工具失败（含重试 1 次后）且 `route!="retrieve"` ⇒ 改道 `knowledge_retrieve`，`reroute_count=1`，再走"首次+1 次重试"；`total_attempts` 全局**硬上限 4**（`for` 前先算 `min(...)`，任何路径不得突破）
  - `faultInject`（决策 K）：命中工具名直接返回 `ToolResult(ok=false, error_code=DEP_UNAVAILABLE)`，不发真实调用，日志记 `faultInject=true`
  - `pipeline.retrieve()` 排序：`sorted(key=(-score, chunk_id))`（D4-05 决定性；既有"降序"断言不受影响）
- **可判定出口**：
  1. 强信号 3 条（`提交工单…`/`统计研发部员工人数`/`员工年假制度是什么`）→ `intentConfidence>=0.55` 且 `route` 分别 `ticket_create`/`db_query`/`retrieve`（与 v1 一致）
  2. 弱信号 2 条（`帮我看看这个`/`嗯那个东西`）→ `intentConfidence<0.55`、`route=="retrieve"`、`routingDecision=="fallback_to_retrieve"`
  3. `INTENT_CONFIDENCE_THRESHOLD=0.99` 重启 → 3 条强信号**全部** `route=="retrieve"`
  4. 先入库任一文档，`faultInject:["ticket_create"]` → `route=="retrieve"`、`toolName=="knowledge_retrieve"`、`degraded==false`、`citationIds` 非空、`retryCount==1`、`rerouteCount==1`、`totalAttempts<=4`
  5. `faultInject:["ticket_create","knowledge_retrieve"]` → `degraded==true`、`errorCode=="DEP_UNAVAILABLE"`、`retryCount==1`、`rerouteCount==1`、`totalAttempts<=4`
  6. 回归：`tests/test_agent.py` 5 例全绿（由 QA 执行）
- **优先级**：P0

### T-I05 — 评测体系：语料 / 标注集 / 指标脚本 / 报告（P0）
- **源文件（6）**：【新】`eval/common.py`、`eval/make_dataset.py`、`eval/validate_dataset.py`、`eval/run_eval.py`、`eval/run_token_compare.py`、`eval/reports/.gitkeep`
- **依赖**：T-I02（chunkId 唯一 + 表格行块）、T-I03（服务可起）；可与 T-I03/T-I04 并行开发
- **实现要点**：见 §7；`make_dataset.py` 支持 `--ascii-fallback`；`run_eval.py` 走 `/internal/ingest`（决策 L）；报告必须含 6 项元信息 + 未达标项 + 局限声明
- **可判定出口**：
  1. `python eval/make_dataset.py` → `eval/corpus/` 生成 ≥6 份语料（含 1 份含表格 PDF、1 份 120 页 PDF、1 份跨文档主题对）+ `eval/corpus_manifest.json` + `eval/dataset.jsonl` 条数 **≥200**，`normal≥120/table≥40/cross_doc≥40`
  2. `python eval/validate_dataset.py` → **退出码 0** 且打印条数与三类分布；人为删一个必填字段 → **退出码 2** 且报文含行号（E15）
  3. `python eval/run_eval.py` → `eval/reports/report.json` + `report.md` 存在，含 `N/top3HitRate/citationAccuracy/crossDocHitRate` + 6 项元信息 + `perQuestion[]`（含命中/未命中原因）
  4. `python eval/run_token_compare.py` → `eval/reports/token_compare.{json,md}`，含每题 `baselineTokens/ragTokens/dropRate`、`avgDropRate/medianDropRate`、样本量
  5. 连续两次 `run_eval.py` → `top3HitRate` **完全一致**（除 `运行时间戳`）（D4-05）
- **优先级**：P0

### 5.1 并行与依赖

```mermaid
graph LR
    T1["T-I01 基础设施与契约层"] --> T2["T-I02 解析层增强"]
    T1 --> T3["T-I03 资源健壮性"]
    T1 --> T4["T-I04 Agent 决策质量"]
    T2 --> T5["T-I05 评测体系"]
    T3 -.服务可起.-> T5
    T3 -.api.py 分段..-> T4
```

- **可并行**：T-I02 / T-I03 / T-I04（T-I01 完成后）；T-I03 与 T-I04 都改 `api.py`，按"不同函数段"分工或串行（推荐顺序 T-I02 → T-I03 → T-I04 → T-I05）
- **串行硬依赖**：T-I05 必须在 T-I02 之后（chunkId 唯一与表格块是评测可信前提）

### 5.2 PRD §10 追溯矩阵（任务列已填）

| 需求 | 验收条目 | 依赖前置 | 改动落点 | 任务 |
|---|---|---|---|---|
| D1-01 | IG1 / D1-01①②③ | — | `parsing/pdf_engines.py` + `parser.py` | T-I02 |
| D1-02 | D1-02 | D1-01 | `parser.py` 页码贯通 + `models.Locator.page` | T-I02 |
| D1-03 | D1-03①②③ | D1-01 | `parsing/ocr.py` + `parser.py` | T-I02 |
| D1-04 | D1-04①②③ / E6 | D1-02, D1-06 | `pdf_engines.py` 表格 + `models.Locator{table,row,col}` | T-I02 |
| D1-05 | IG2 / D1-05①②③ / E7,E8 | D1-01 | `parsing/batcher.py` + `parser.py:parse_document` + `api.py:_ingest_one` | T-I02 |
| D1-06 | D1-06 | — | `parsing/chunker.py`（F12） | T-I02 |
| D2-01 | IG3① / D2-01①②③ / E9 | D1-05 | `core/concurrency.py` + `api.py` | T-I03 |
| D2-02 | IG3② / D2-02①②③ / E10,E11 | — | `core/monitor.py` + `api.py:health/ingest` | T-I03 |
| D2-03 | IG4 / D2-03①②③ | — | `docker-compose.yml`（静态断言 + 进程级注入） | T-I01 |
| D2-04 | D2-04 / E12 | D2-03 | `api.py:chat_stream`（`noHits/degraded`）+ `health.vectorCount` | T-I03 |
| D2-05 | D2-05 | D2-02 | `core/watchdog.py`（P1） | T-I03 |
| D3-01 | IG5 / D3-01①②③④ | — | `agent/scoring.py` + `agent/graph.py:route` | T-I04 |
| D3-02 | IG6 / D3-02①②③ / E13,E14 | D3-01 | `agent/graph.py:invoke/_reroute/_fallback` + `api.py:agent_invoke` | T-I04 |
| D3-03 | IG0 / D3-03 | D3-01, D3-02 | `tests/test_agent.py` 回归（QA） | T-I04 |
| D4-01 | D4-01 | D1-06, D1-04 | `eval/make_dataset.py` + `dataset.jsonl` + `validate_dataset.py` | T-I05 |
| D4-02 | IG7 / D4-02 | D4-01 | `eval/run_eval.py` | T-I05 |
| D4-03 | D4-03 | D4-01 | `eval/run_token_compare.py` | T-I05 |
| D4-04 | IG8 / D4-04 | D4-02, D4-03 | 报告模板（`run_eval`/`run_token_compare` 内） | T-I05 |
| D4-05 | D4-05 | D4-02 | `rag/pipeline.py` 稳定排序 + `eval/common.py` | T-I04 / T-I05 |
| IG0 | 全部 P0 | — | `tests/` 全量回归（QA 新增用例 + 42 例不改） | T-I01–T-I05 |

---

## 6. 依赖与安装

### 6.1 `agent/requirements.txt` 增量

```txt
# ===== 增量：解析层（P0） =====
pdfplumber>=0.11.4        # PDF 主引擎（文本 + extract_tables + to_image 渲染）
pypdf>=5.1.0              # PDF 回退引擎（保持 v1 降级承诺；当前环境未装）

# ===== 增量：资源监控（P0，可选语义） =====
psutil>=5.9.0             # 内存监控；缺失时 monitor="unavailable"，不阻断（E11）

# ===== 增量：仅评测语料生成（不进入服务运行时依赖） =====
reportlab>=4.2.0          # eval/make_dataset.py 生成含表格 PDF / 120 页 PDF

# ===== 可选：OCR（P1，另需系统 tesseract 二进制） =====
pytesseract>=0.3.13
```

### 6.2 本机安装命令（ENV 实测后）

```bash
# P0 必装（服务运行时 + 语料生成）
python -m pip install "pdfplumber>=0.11.4" "pypdf>=5.1.0" "reportlab>=4.2.0"
# psutil 本机已装 7.2.2，无需安装；若缺失：python -m pip install "psutil>=5.9.0"

# OCR：本机无 tesseract 二进制 ⇒ 装了也只能验证"降级"路径，按需
python -m pip install "pytesseract>=0.3.13"   # 可选

# 校验
python -c "import pdfplumber,pypdf,psutil,reportlab;print('deps-ok')"
```

### 6.3 环境限制与替代验证

| 限制 | 影响 | 替代方案 |
|---|---|---|
| 无 `tesseract` 二进制 | OCR 成功路径无法验证 | 只验证 E1/E2 降级与 `parserInfo.ocr=false/skippedPages`（PRD O1 已声明） |
| 无 Docker daemon | 容器自愈无法真跑 | `docker compose config --format json` 静态断言 + 进程级 kill/restart 注入（ENV7 已验证可执行） |
| 无 Maven | Java 改动不可构建 | 决策 G：P0 验收面 = Python `/internal/*`；Java 改动 P1 |
| `pdfplumber` 中文提取依赖字体 | 表格题语料可能乱码 | 语料用 reportlab 内置 CID 字体 `STSong-Light`；失败则 `--ascii-fallback` 生成英文表格并**在报告标注** |

---

## 7. 评测设计（D4）

### 7.1 目录与产物

```
eval/
├── common.py                 # 内部 HTTP 客户端、estimate_tokens、语料/标注加载、报告写出
├── make_dataset.py           # 生成 corpus/ + corpus_manifest.json + dataset.jsonl
├── validate_dataset.py       # 校验，退出码 0 / 2
├── run_eval.py               # 入库 → 逐题检索 → 指标 → reports/report.{json,md}
├── run_token_compare.py      # 50 问 vs 全文基线 → reports/token_compare.{json,md}
├── corpus/                   # 生成物
│   ├── hr_handbook.md        # 年假/考勤（normal）
│   ├── travel_policy.txt     # 差旅报销（normal）
│   ├── table_policy.pdf      # 含 2×3 表格（table 主源）
│   ├── it_ops.md             # IT 运维（cross_doc 之一）
│   ├── safety_rules.md       # 安全生产（cross_doc 之二）
│   └── pages_120.pdf         # 120 页（D1-05 样本，固定 PAGE n MARKER）
├── corpus_manifest.json      # docId → [{chunkId, text, headings}]
├── dataset.jsonl             # ≥200 条标注
└── reports/{report.json,report.md,token_compare.json,token_compare.md}
```

### 7.2 `dataset.jsonl` 字段规范（D4-01）

| 字段 | 类型 | 必填 | 规则 |
|---|---|---|---|
| `id` | string | ✔ | `q001…`，全局唯一 |
| `type` | string | ✔ | ∈ `{normal, table, cross_doc}` |
| `question` | string | ✔ | 非空、去重后唯一 |
| `expected_doc_ids` | string[] | ✔ | ≥1，元素 ∈ manifest docId |
| `expected_chunk_ids` | string[] | ✔ | ≥1，匹配 `^doc_[A-Za-z0-9_]+#c\d{4}$` 且**存在于 manifest** |
| `expected_answer_keywords` | string[] | ✔ | ≥1，须为对应 chunk 文本子串 |
| `top_k` | int | ✖ | 缺省用 `EVAL_TOP_K` |
| `notes` | string | ✖ | 生成方式说明 |

**分布要求**：`N≥200`；`normal≥120`、`table≥40`、`cross_doc≥40`（PRD D4-01）。`cross_doc` 题必须 `len(expected_doc_ids)≥2`。

**生成策略（保证 `expected_chunk_ids` 可真实取回）**：
1. `make_dataset.py` 先落语料（内容确定性常量）；
2. 用**固定 docId**（`doc_eval_hr`/`doc_eval_travel`/`doc_eval_table`/`doc_eval_it`/`doc_eval_safety`）直接调用 `Parser().parse_document()` + `Chunker().chunk_many()`（不依赖运行中的服务）；
3. 按"答案关键词 → 首次出现的 chunk"定位 `chunkId`，写入 `corpus_manifest.json`；
4. 由关键词模板批量生成题目：normal 题取单 chunk 的显式事实；table 题取"表头词 + 行值"；cross_doc 题要求两篇文档均出现同一主题词；
5. 生成后**自检**：每条 `expected_chunk_ids ⊆ manifest`、`expected_answer_keywords ⊂ chunk.text`，不满足则不写该条（宁少不假）。

### 7.3 指标公式（脚本计算，人工可抽验）

| 指标 | 公式 | 备注 |
|---|---|---|
| `top3HitRate` | `|{q : hits_q[0:K] ∩ expected_chunk_ids_q ≠ ∅}| / N`，`K=EVAL_TOP_K=3` | 分母恒为 N（含 `errored` 题，计未命中） |
| `citationAccuracy`（micro precision） | `Σ_q |hits_q ∩ expected_q| / Σ_q |hits_q|` | 分母 0 → 记 `0.0` 并计入 `noHitsCount` |
| `crossDocHitRate` | `|{q ∈ cross_doc : set(expected_doc_ids_q) ⊆ {hits_q[0:K].docId}}| / |cross_doc|` | **分母 = 跨文档题数**（PRD D4-02） |
| `baselineTokens` | `estimate_tokens(语料全文拼接)` | 每题相同；报告须给语料总字符数 |
| `ragTokens` | `estimate_tokens("".join(hits_q[0:K].text)) + estimate_tokens(answer_q)` | `answer_q` 取 `/internal/chat/stream` 的 `result.answer` |
| `dropRate` | `(baselineTokens - ragTokens) / baselineTokens` | 保留 4 位小数 |
| `avgDropRate` / `medianDropRate` | `mean(dropRate)` / `median(dropRate)` | 样本量 = `min(EVAL_TOKEN_SAMPLE_SIZE, N)` |

`estimate_tokens(text)`（唯一口径，写入报告）：`cjk = count(ch in \u4e00-\u9fff)`；`other = len(text) - cjk`；`return ceil(cjk + other/4)`（对应 PRD Q4）。

### 7.4 报告模板（`report.md` 骨架，必含 6 项元信息）

```
# 检索评测报告（增量 v1.1）
1. 元信息
   - 样本量 N = 2xx（sampleSizeAdequate = true/false）
   - 语料来源 = 自建样例/合成语料（决策 F，非生产语料）
   - RAG_MODE = memory ｜ Embedding = HashEmbedding(256) ｜ Reranker = RuleReranker
   - 运行时间戳 = 2026-..-..T..:..:..Z
   - 检索 TopK = 3
   - EVAL_DATASET_PATH / EVAL_CORPUS_DIR（可追溯）
2. 指标（脚本计算值，禁止手改）
   | 指标 | 值 | 分子/分母 |
   top3HitRate | 0.xxxx | n/N
   citationAccuracy | 0.xxxx | n/m
   crossDocHitRate | 0.xxxx | n/m（分母=跨文档题数）
   errored / noHitsCount / duplicateIngest
3. 分类别：top3HitRate(normal/table/cross_doc)
4. 未达标项列表（如 top3HitRate < 88% → 原样列出 + 归因"哈希向量无语义召回"）
5. 局限声明（PRD §9 五条 + 决策 F 语料声明）
6. 逐题明细见 report.json.perQuestion[]
```

`token_compare.md` 额外必含：语料总字符数、`estimate_tokens` 口径、样本量、`avgDropRate/medianDropRate`、`baselineTokens` 抽验说明。

### 7.5 退出码约定（超集，明确因果）

| 码 | 含义 | 触发 |
|---|---|---|
| 0 | 正常（指标不达标也算正常，如实报告） | 参数/文件齐备 |
| 2 | 输入缺陷 | `EVAL_DATASET_PATH` 缺失 / JSONL 解析失败 / 缺必填字段（**不生成报告**，E15） |
| 3 | 服务不可达 | `/internal/health` 探活失败（新增，避免"空报告"） |

---

## 8. 兼容与回归策略

### 8.1 只加字段、不改不删（逐条保证）

| 契约 | v1 字段 | 增量方式 | 兼容证据 |
|---|---|---|---|
| `locator` | `page/offset/paragraph/start/end` | 追加 `table/row/col/ocr`；`from_dict` 缺失容错 | 旧 SQLite `locator_json` 反序列化不抛（`_opt_int`） |
| I2 入库 `data` | `docId/chunkCount/duplicate/results[]` | 顶层与 results 项各追加 `parserInfo` | 既有断言只取旧键 |
| I5 Agent | `route/answer/result/citationIds/degraded/retryCount/toolName/agentCallId/errorCode` | 追加 `intentConfidence/routingDecision/rerouteCount/totalAttempts` | Java `@JsonIgnoreProperties(ignoreUnknown=true)` 忽略未知字段 → 旧 jar 不报错 |
| I7 health | `status/mode/providers/adapters/vectorCount/toolCount/timestamp` | `data.details.{memory,parser,embed}` | `test_python_internal` 只断言 `mode/adapters/vectorCount` |
| I1 `done` | `.../degraded/...` | `result.noHits`（Python 内部；Java 透传 P2 未做） | D2-04 判据用 `degraded`，旧 jar 已满足 |
| `retryCount` 语义 | 首工具重试次数 ≤1 | **不变**；新行为另用两字段 | `tests/test_agent.py` `retryCount` 断言不受影响 |

### 8.2 五个高风险回归点与保证点

| # | 风险 | 保证点 |
|---|---|---|
| R1 | chunker 改全局计数 → 单文档编号偏移 | `chunk()` 默认 `index_offset=0`；`chunk_many` 只在多 Document 时叠加 ⇒ 单段落/单文档编号与 v1 逐字一致（`#c0000` 起） |
| R2 | `page` 由 1 改为真实页码 | 旧断言只校验 `locator` 存在与 `text in DOC_TEXT`，未断言 `page==1`（已核对 `test_documents.py`）；DOCX 仍 `page=1` |
| R3 | chat 置 `degraded=true` 误伤正常路径 | 仅 `citationIds==[]` 时置位；`test_chat_sse` 先入库再问，`citationIds` 非空 ⇒ 不受影响 |
| R4 | 路由加置信度改变既有三类判定 | `IntentScorer` **复刻 v1 判定优先级**，置信度只决定"是否回落"，不改变已选中意图的 route；`test_agent.py` 三类样本 route 不变 |
| R5 | `_ingest_one` 改 async / 下放线程引发 SQLite / 事件循环问题 | `SQLiteDocStore` 已用 `threading.RLock` + 每次调用独立连接（已实读），线程安全；`to_thread` 只包 CPU/IO 同步段 |

### 8.3 测试策略（新增而非改旧）

| 文件 | 归属 | 覆盖 |
|---|---|---|
| `tests/test_parser_enhance.py` | QA 新建 | D1-01..06、E3,E4,E5,E6,E7,E8 |
| `tests/test_resource_guard.py` | QA 新建 | D2-01/02/04、E9,E10,E11,E12 |
| `tests/test_agent_routing.py` | QA 新建 | D3-01/02、E13,E14 |
| `tests/test_eval_pipeline.py` | QA 新建 | D4-01..05、E15,E16,E17 |
| `tests/test_agent.py`、`test_documents.py`、`test_chat_sse.py`、`test_python_internal.py`、`test_auth.py`、`test_zz1/zz2` | **保持原样** | IG0：42/42 不得下降 |

> 硬约束（PRD Q8）：**禁止删除或弱化既有 42 例断言**；新增用例只能追加文件或在**新文件**内新增。

---

## 9. 待明确事项（附默认假设，不阻塞执行）

| # | 问题 | 默认假设（执行口径） | 撤销条件 |
|---|---|---|---|
| IU1 | 网关是否必须透传新字段 | **不必**：P0 验收面 = Python `/internal/*`（决策 G）；Java 三文件改动 P1 | 提供可用 Maven → 重建 jar 并启用网关断言 |
| IU2 | `noHits` 是否需在 Java `done` 中暴露 | 否（`degraded` 已表达）；Java `ChatDtos` 加字段列为 P2 | 前端需要区分"空引用"与"降级" |
| IU3 | `locator.col` = 列数还是列号 | **列数**（决策 M） | 需单元格级定位 |
| IU4 | `locator.row` 是否含表头行 | **不含**，数据行从 1 起；表头拼进每行文本 | 表格题需引用表头本身 |
| IU5 | 表格块文本模板 | `"表头1 \| 表头2\n值1 \| 值2"`（换行分隔表头与数据） | 检索效果不佳 → 改单行 `\|` 拼接 |
| IU6 | "psutil 缺失"如何验证 | 主路径：`MEMORY_CHECK_ENABLED=false` → `monitor="unavailable"`；补充：单测 `sys.modules['psutil']=None` | 允许卸载本机 psutil（会破坏其它工具，故不采用） |
| IU7 | `embedConcurrencyPeak` 口径 | 进程生命周期最大值；`MAX_CONCURRENT_EMBED=1` 断言需**重启**后测量 | 需要按窗口统计 → 加 `/internal/metrics/reset` |
| IU8 | 表格 PDF 中文字体 | reportlab CID 字体 `STSong-Light`；提取失败 → `--ascii-fallback` | 提供真实企业 PDF 语料 |
| IU9 | 评测语料 docId | 固定 `doc_eval_*`（保证 chunkId 稳定可复跑） | 改随机 docId（会破坏 D4-05 确定性） |
| IU10 | `run_eval` 入库通道 | `/internal/ingest` + `X-Internal-Token`（决策 L） | 提供可重建 jar 后 `--via gateway` |
| IU11 | watchdog 与 `uvicorn --reload` 共存 | 不支持同时使用（watchdog 自带子进程管理） | 需要热重载调试 → 关 watchdog |

---

## 10. 失败模式 → 机制落点（PRD E1–E17 全覆盖）

| # | 场景 | 机制 | 落点文件 | 输出标记 |
|---|---|---|---|---|
| E1 | OCR 缺失 | 三重探测失败 ⇒ `enabled=false`，无文字层页计 `skippedPages` | `parsing/ocr.py` | 200 + `ocr=false` + `skippedPages>0` |
| E2 | OCR 单页失败 | 单页 `try/except`，累加 `skippedPages`，继续 | `parser._parse_pdf` | 200 + `chunkCount>0` |
| E3 | pdfplumber 缺失 | resolver 跳过 → pypdf | `parsing/pdf_engines.py` | `engine="pypdf"` |
| E4 | 双引擎皆缺 | 抛 `UnsupportedFormatError` | `parser._parse_pdf` | 400 `UNSUPPORTED_FORMAT` |
| E5 | PDF 损坏/加密 | 引擎异常 → `ApiError(INVALID_PARAM)`，message 不含堆栈 | `parser.py` + `api.py` | 400 `INVALID_PARAM` |
| E6 | 表格错位 | 列对齐补齐 + `tableAligned=false` | `pdf_engines` 表格规整 | `col` 一致、`tableAligned=false` |
| E7 | 分批部分成功 | 批级 try/except 累积 `failedBatches` | `parsing/batcher.py` | 200 + `partial=true` |
| E8 | 分批全失败 | 无 document ⇒ 400 | `api._ingest_one` | 400 `INVALID_PARAM` |
| E9 | 并发排队超时 | `ConcurrencyGate` `wait_for` | `core/concurrency.py` | 503 + `queueWaitMs/retryAfterMs` |
| E10 | 内存超阈值 | `guard_heavy()` 只拦重量级入口 | `core/monitor.py` + `api.ingest` | 503 + `memoryMb/limitMb`；health 200 |
| E11 | psutil 缺失 | `monitor="unavailable"`，不误报 DOWN | `core/monitor.py` | health `memory.monitor="unavailable"` |
| E12 | 重启后向量空 | `no_hits ⇒ degraded=true` | `api.chat_stream` | `degraded=true` + `noHits=true` |
| E13 | 工具失败→reroute 成功 | reroute 阶段 | `agent/graph.py` | `degraded=false` + `rerouteCount=1` |
| E14 | 工具+检索均失败 | 兜底节点 + 硬上限 4 | `agent/graph.py` | `degraded=true` + `totalAttempts≤4` |
| E15 | 评测集缺失/格式错 | 校验器前置 | `eval/validate_dataset.py` | exit 2 + 不生成报告 |
| E16 | 评测集条数不足 | 放行 + 标注 | `eval/run_eval.py` 报告 | `sampleSizeAdequate=false` |
| E17 | 单题检索异常 | 逐题 try/except | `eval/run_eval.py` | `errored=n` 且 N 不变 |

---

## 11. 共享知识（工程师必读）

1. **错误码**：新增拒绝一律复用既有 `DEP_UNAVAILABLE(503)` / `INVALID_PARAM(400)` / `UNSUPPORTED_FORMAT(400)`，**不新增错误码**（两端字符串必须一致）。
2. **响应包裹**：非 SSE 一律 `{code,data,message}`；SSE 不包裹（`event:`/`data:` 行协议）。
3. **数值规范**：分数 `[0,1]` 保留 4 位小数；时间 ISO 8601 UTC；日志一行 JSON 且新字段必须登记进 `config.LOG_FIELDS`。
4. **惰性导入**：仅 `parsing/pdf_engines.py` 与 `parsing/ocr.py` 可 `import` 可选库；`rag/`、`agent/`、`api.py` 严禁直接 import。
5. **不改的门**：`retryCount` 语义、三类路由结果、`chunkId` 格式 `{docId}#c{NNNN}`、`/internal/*` 必须过 `X-Internal-Token`。
6. **文档自检**：每次改完 `api.py`，必须回归跑既有两个高频断言——`done.citationIds` 非空（有数据时）与 `/internal/health` 200（任何内存状态）。
