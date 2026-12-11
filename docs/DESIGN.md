# 企业知识库智能问答 Agent 平台 — 系统设计文档（DESIGN）

| 项 | 内容 |
|---|---|
| 文档版本 | v1.0 |
| 作者 | 高见远（Gao）· Architect |
| 上游输入 | `docs/PRD.md` v1.0（许清楚） |
| 项目标识 | `enterprise_kb_agent` |
| 技术栈 | Java 17 / Spring Boot 3.4.x / Spring WebFlux / Spring AI 1.0.x；Python 3.11 / FastAPI / LangGraph；Milvus / Redis / MySQL / Docker Compose |
| 交付形态 | 单次批量编码；双服务；`RAG_MODE=memory|real` 一处切换全局生效 |
| 源文件规模 | 51 个（Java 25 + Python 24 + 编排/配置 2），全部在本文第 2 节精确列出 |

> 本文是工程师实施的**唯一依据**。第 2 节文件清单 + 第 5 节任务列表 + 第 7 节共享知识三者必须同时满足。

---

## 1. 实现方案与技术选型

### 1.1 核心难点与破解思路

| # | 难点 | 破解思路 | 对应 PRD |
|---|---|---|---|
| D1 | **零外部依赖可启动**：Java 不能因 Milvus/Redis/MySQL 连不上而启动失败；Python 不能强依赖 pymilvus/langgraph | 六类能力抽象为端口（Port）：`Embedding / VectorStore / Reranker / LLM / DocStore / Cache / AgentGraph`；`factory.py` 按 `RAG_MODE` 装配 `Memory*/Hash*/Rule*/Mock*` 或 `Real*`；Java 侧 Redis/Cache Bean 用 `@ConditionalOnProperty` 装配，缺失时不创建 | P0-08, G5 |
| D2 | **真流式 SSE**：不能伪流式一次返回 | Python Mock LLM 与 OpenAI LLM 均实现异步生成器逐 token yield；FastAPI `StreamingResponse` 输出内部 SSE；Java WebFlux `WebClient.bodyToFlux` 逐事件中继到 `SseEmitter`/`Flux<ServerSentEvent>`；缓存命中与本地降级也按事件序列发出 | P0-01, US-E3 |
| D3 | **服务隔离**：Python 挂掉 Java 仍 UP 且返回 `degraded=true` | Resilience4j CircuitBreaker + 超时（connect 500ms / response 3s）+ `LocalFallbackService` 确定性逐 token 兜底；健康指示器中 Python 状态写入 `details`，**不拉低 overall status** | P0-02, I7 |
| D4 | **引用可追溯**：答案 100% 带段落 ID 且能跳原文 | `chunkId = {docId}#c{index:04d}` 同时作为 citationId；chunk 元数据存 `locator{page,offset,paragraph}`；DocStore 持久化原文片段；I4 按复合键取回 | P0-03, P0-04 |
| D5 | **MCP 只写声明即接入** | `ToolRegistry` 扫描 `config/mcp_tools/*.yaml`，产出 MCP `tools/list` 兼容 JSON Schema；`ToolExecutor` 按 `exec.type`（internal/http/sql/mcp）数据驱动分发；新增 HTTP/SQL 工具仅落一份 YAML，热加载无需改编排核心 | P0-07, G4 |
| D6 | **幂等与重放**：并发重复入库、SSE 重放不重复扣费/建单 | 入库以 `docId` 为幂等键 + 内容哈希比对，重复返回 `duplicate=true`；Java 侧以 `sha256(sessionId + normalized(question) + topK)` 作为缓存键天然去重；工单工具以同一 `requestId` 为幂等键 | P0-03, 6.3 |

### 1.2 框架与版本选型

| 层 | 选型 | 版本 | 理由 | 降级兼容 |
|---|---|---|---|---|
| Java 运行时 | JDK | 17 (LTS) | PRD 指定 | — |
| Java 框架 | Spring Boot | 3.4.5 | WebFlux 原生 SSE、Actuator 健康分组 | — |
| Java Web | `spring-boot-starter-webflux` | 随 Boot | `WebClient` 流式中继是硬需求；MVC 的 `RestTemplate` 无法逐事件转发 | 基线 |
| Java 安全 | `spring-boot-starter-security` | 随 Boot | `WebFilter` 链实现 401；不自造 Filter 容器 | 基线 |
| Java 韧性 | `resilience4j-spring-boot3` | 2.3.0 | 声明式 CircuitBreaker + TimeLimiter，优于手写状态机 | 基线（无外部依赖） |
| Java AI | `spring-ai-bom` + `spring-ai-client-chat` | 1.0.0 | 遵循 PRD 技术栈；预留 Java 侧兜底 ChatClient 抽象，核心生成在 Python（见 §1.4 决策 A6） | 基线（仅类型，不实例化模型） |
| Java 缓存 | `spring-boot-starter-data-redis` | 随 Boot | real 模式启用；`@ConditionalOnProperty(cache.mode=redis)` 保护 | **可选** |
| Java 工具 | Lombok | 1.18.36 | 减少 DTO 样板 | 基线 |
| Python 运行时 | CPython | 3.11+ | PRD 指定 | — |
| Python Web | FastAPI / uvicorn | 0.115.x / 0.34.x | `StreamingResponse` 原生异步流、Pydantic 校验 | 基线 |
| Python 数据 | pydantic / httpx / PyYAML | 2.9.x / 0.27.x / 6.0.x | DTO 校验、HTTP 工具、YAML 声明加载 | 基线（纯 pip，无外部服务） |
| Python Agent | langgraph | 0.2.x | 状态机编排；**仅 real 模式导入**，memory 模式用 `RuleGraphAgent` | **可选** |
| Python LLM | openai | 1.54.x | OpenAI-compatible base_url/key/model；real 模式 | **可选** |
| Python 向量库 | pymilvus | 2.5.x | real 模式；memory 模式用 `MemoryVectorStore`（numpy-free 纯 Python） | **可选** |
| Python 存储 | SQLAlchemy / pymysql | 2.0.x / 1.1.x | real 模式 MySQL；memory 模式用标准库 `sqlite3` | **可选** |
| Python 解析 | pypdf / python-docx | 5.x / 1.2.x | PDF/DOCX；MD/TXT 标准库即可；real & memory 均可用，缺库时自动跳过对应格式并记 `UNSUPPORTED_FORMAT` | **可选** |
| Python 重排 | sentence-transformers | 3.x | Cross-Encoder 可选升级；基线用规则打分 | **可选** |
| 编排 | Docker Compose | v2.24+ | 单机一键启动 | — |

### 1.3 架构模式

- **分层 + 端口适配器（Hexagonal）**：`api → service/rag/agent → ports → adapters`。所有外部组件只在 `adapters/` 出现，核心不 import 具体库。
- **BFF 模式**：Java 网关是唯一公网入口（I1–I7 全在 Java），Python 仅暴露 `/internal/*`，杜绝绕过鉴权。
- **工厂 + 环境变量策略**：`RAG_MODE` 主开关，`*_PROVIDER=auto` 时由主开关推导，显式设置可覆盖。
- **注册表 + 数据驱动分发**：MCP 能力不是 switch-case，而是 YAML 声明 + 通用执行器。
- **响应式中继**：Java 全链路 Reactor（`Mono`/`Flux`），避免阻塞线程导致 SSE 卡顿。

### 1.4 关键方案取舍（PRD 5 项逐项确认 + 本设计新增 3 项）

**PRD §4.3 五项：全部采纳，补充落地口径**

| 决策点 | PRD 推荐 | 本设计 | 理由 | 撤销条件 |
|---|---|---|---|---|
| 双服务通信 | HTTP REST + 内网 Token | ✅ 确认；Java `WebClient` + `X-Internal-Token` 头；超时 connect 500ms / response 3s | 与 SSE 中继天然契合；gRPC 需 proto 且流式调试成本高 | 跨服务 P99 >200ms 且成瓶颈 → 改 gRPC |
| 降级 Embedding | n-gram 哈希向量 | ✅ 确认；`HashEmbedding(dim=256, n=2/3)`，字符级 + 词级双通道 | 零依赖、确定性、毫秒级；仅保证可运行，召回质量不代表真实模式 | 降级模式要求语义召回 → 改本地 MiniLM |
| 重排 | 规则打分 | ✅ 确认；`score = 0.6·词命中率 + 0.3·位置衰减 + 0.1·长度归一` | 零依赖低延迟；real 模式通过 `RERANKER_PROVIDER=cross_encoder` 一行切换 | Top-3 命中率 <88% → 切 Cross-Encoder |
| Agent 编排落点 | LangGraph（Python） | ✅ 确认；real 用 `StateGraph`，memory 用同构 `RuleGraphAgent` | 状态机清晰；两端同构保证降级行为一致 | 端到端 >3.5s → 精简节点/降 topK |
| 缓存键 | 问题归一化哈希 | ✅ 确认；归一化 = 去空白/标点/大小写 + NFKC，键 `qa:{sha256(norm+'|'+topK)}` | 精确简单、零误命中；且天然满足 SSE 重放幂等 | 业务要求同义问法命中 → 改语义缓存 |

**本设计新增决策（同样给候选/取舍/撤销）**

| # | 决策点 | 候选 A | 候选 B | 推荐 & 理由 | 撤销条件 |
|---|---|---|---|---|---|
| A6 | Spring AI 的职责边界 | Java 侧用 Spring AI 直接调 LLM 生成 | Java 仅保留 Spring AI 抽象，生成统一在 Python | **B**：避免双LLM链路导致引用/缓存/降级逻辑分裂；Spring AI 作为 Java 侧兜底 ChatClient 预留，遵循 PRD 技术栈而不增加运行风险 | 要求 Java 侧独立生成答案（Python 完全不可用时也要真实生成） |
| A7 | Python 挂掉时的健康语义 | Python 依赖 DOWN 拉低 overall → 网关被摘流量 | overall 恒 UP，`details.kbAgent.reachable=false` + 独立 `/health` 展示 DOWN | **B**：严格满足 P0-02「`/actuator/health` 仍 UP」，同时 I7「依赖不可用明确标注 DOWN」在 details 中体现 | 运维要求网关随 Python 一起被摘流 |
| A8 | 缓存归属 | 缓存放 Python（改写 RAG 链路） | 缓存放 Java 网关，命中即短路不发跨服务调用 | **B**：一次命中即可同时满足 `cacheHit=true` 与「检索调用次数不增加」的可判定验收；Python 侧零改动 | 需要 Python 内部工具（非 chat 接口）也共享缓存 |

### 1.5 数据、外部依赖与配置项显式清单

| 类别 | 项 | 基线（memory） | 真实（real） | 配置键 |
|---|---|---|---|---|
| 主开关 | 模式 | `memory` | `real` | `RAG_MODE` |
| 网关鉴权 | 签名密钥 | 环境变量必填 | 同左 | `AUTH_SECRET` |
| 内网隔离 | 共享 Token | 环境变量必填，两端一致 | 同左 | `INTERNAL_TOKEN` |
| 缓存 | Provider | `MemoryQaCache` | `RedisQaCache` | `GATEWAY_CACHE_MODE`（空则随 RAG_MODE） |
| 缓存 | Redis | 不用 | `REDIS_HOST/PORT/DB` | 同上 |
| 向量 | Provider / Embedding | `MemoryVectorStore` + `HashEmbedding(dim=256)` | `MilvusVectorStore` + `OpenAIEmbedding` | `VECTORSTORE_PROVIDER`、`EMBEDDING_PROVIDER` |
| 向量 | Milvus | 不用 | `MILVUS_URI`、`MILVUS_COLLECTION` | 同上 |
| 重排 | Provider | `RuleReranker` | `CrossEncoderReranker`（可选） | `RERANKER_PROVIDER` |
| 生成 | Provider | `MockLLM`（逐 token 确定性输出） | `OpenAIChatLLM`（stream=true） | `LLM_PROVIDER`、`OPENAI_BASE_URL/KEY/MODEL` |
| 元数据/工单 | Provider | `SQLiteDocStore` + `MockTicketStore`（文件 `agent/data/kb.sqlite3`） | `MySQLDocStore` + `MySQLTicketStore` | `DOCSTORE_PROVIDER`、`TICKETSTORE_PROVIDER`、`MYSQL_*` |
| 解析 | 格式 | TXT/MD 必达；PDF/DOCX 装可选库后可用 | 全部 | `PARSE_FORMATS`（白名单） |
| 分块 | 大小/重叠 | `512 / 64` | 同左 | `CHUNK_SIZE`、`CHUNK_OVERLAP` |
| Agent | 重试上限 | `1`（首次+1次，恰1次） | 同左 | `AGENT_MAX_RETRIES=1` |
| 网关 | 限流 | 60 次/分钟/appId（令牌桶） | 同左 | `RATE_LIMIT_CAPACITY`、`RATE_LIMIT_REFILL` |
| 网关 | 超时 | 500ms 连接 / 3s 响应 | 同左 | `AGENT_CONNECT_TIMEOUT_MS`、`AGENT_RESPONSE_TIMEOUT_MS` |
| 追踪 | 请求 ID | Java 生成 `X-Request-Id` 并透传 | 同左 | 自动 |

### 1.6 失败模式与设计机制映射（穷举 PRD §6.3）

| 失败维度 | 场景 | 设计机制 | 落点文件 | 输出标记 |
|---|---|---|---|---|
| 空值 | question/token 空 | `InputValidator` 前置拦截；`AuthFilter` 前置拦截 | `ChatService`, `AuthFilter` | 400 `INVALID_PARAM` / 401 `UNAUTHORIZED` |
| 非法值 | 越权、非法 token、格式越界 | `AuthService.verify` 签名校验；扩展白名单；Pydantic 严格模式 | `AuthService`, `api.py` | 401 / 403 / 400，审计日志 |
| 超长 | question >2000；文件 >20MB | 截断至 2000 并置 `truncated=true`；文件直接 413 | `InputValidator`, `api.py` | `truncated=true` / 413 |
| 超时 | LLM / Python 响应超时 | WebClient timeout → CircuitBreaker → `LocalFallbackService`；Python 内工具 timeout 后重试 1 次 | `AgentClientImpl`, `graph.py` | `degraded=true`；完全无响应 504 |
| 依赖不可用 | Milvus/Redis/MySQL/Key 缺失 | 工厂装配 Memory 实现；网关缓存走内存 | `factory.py`, `AppConfig` | `degraded=true`，`/health` details 标注 DOWN |
| 并发冲突 | 同 docId 并发入库 | DocStore `INSERT ... ON CONFLICT DO NOTHING`（sqlite/mysql 同语义）+ 内存锁 | `docstore.py` | `duplicate=true` |
| 重放 | 同 SSE 请求重放 | 缓存键即幂等键，命中直接返回；工单 `requestId` 唯一约束 | `CacheKeyUtil`, `ticket store` | `cacheHit=true`，不重复建单 |
| 部分成功 | 批量入库部分失败 | 逐文档处理，聚合 `results[]{docId, ok, reason}` | `api.py` | 200 + 明细，成功项不回滚 |

---

## 2. 完整文件清单（工程师唯一实施依据）

> 路径相对项目根 `E:/实习/`。`[Txx]` 为所属任务（见 §5）。

### 2.1 根目录 / 编排（2）

| 相对路径 | 一句话职责 | 任务 |
|---|---|---|
| `docker-compose.yml` | 编排 `kb-gateway`、`kb-agent`；`real` profile 下追加 Redis/Milvus/MySQL，默认仅起两服务 | T01 |
| `.env.example` | 全部环境变量样例与注释（主开关、Token、各 Provider 凭据） | T01 |

### 2.2 Java 网关 `gateway/`（25）

| 相对路径 | 一句话职责 | 任务 |
|---|---|---|
| `gateway/pom.xml` | 声明 Boot 3.4.5 / WebFlux / Security / Actuator / Resilience4j / Spring AI / 可选 Redis / Lombok | T01 |
| `gateway/src/main/resources/application.yml` | 端口、Actuator 分组、超时、限流、缓存开关、日志格式默认值 | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/GatewayApplication.java` | Spring Boot 启动类 | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/config/GatewayProperties.java` | `@ConfigurationProperties`  typed 配置（auth/ratelimit/cache/agent/mode） | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/config/AppConfig.java` | 装配 `WebClient`（内网 Token 过滤器、超时）、`QaCache` 工厂 Bean、Resilience4j 实例 | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/dto/ChatDtos.java` | `ChatRequest`、`ChatEvent`（token/citation/result/done/error）、`ChatDonePayload` 记录 | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/dto/DocumentDtos.java` | `IngestRequest/Response`、`RetrieveRequest/Response`、`ChunkResponse` 记录 | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/dto/AgentDtos.java` | `AgentInvokeRequest/Response`、`TokenRequest/Response`、`HealthView` 记录 | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/client/AgentClient.java` | Python 内部服务调用端口接口（流式 + 4 个单发方法） | T01 |
| `gateway/src/main/java/com/enterprise/kb/gateway/common/ApiTypes.java` | `ErrorCode` 枚举、`ApiResponse<T>`、`ApiException`、全局常量（头名/前缀/标记） | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/common/GlobalExceptionHandler.java` | `@RestControllerAdvice` 统一异常→`{code,data,message}` 与 HTTP 状态 | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/auth/AuthService.java` | HMAC-SHA256 签发/校验 `accessToken`（无第三方 JWT 库） | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/auth/AuthFilter.java` | `WebFilter`：白名单放行 I6/I7，其余校验 Bearer Token，401 | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/auth/AuthController.java` | I6 `POST /api/v1/auth/token` | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/ratelimit/RateLimitService.java` | 按 appId 内存令牌桶，`tryAcquire` 返回 bool | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/ratelimit/RateLimitFilter.java` | `WebFilter`：鉴权后限流，超限 429 `RATE_LIMITED` | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/cache/QaCache.java` | 缓存端口接口 + `CacheKeyUtil`（NFKC 归一化/哈希） | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/cache/MemoryQaCache.java` | `ConcurrentHashMap` + 容量上限 LRU 基线实现 | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/cache/RedisQaCache.java` | real 模式 Redis 实现（`@ConditionalOnProperty`） | T02 |
| `gateway/src/main/java/com/enterprise/kb/gateway/client/AgentClientImpl.java` | `WebClient` 实现：注入 `X-Internal-Token`/`X-Request-Id`，`bodyToFlux` 逐事件中继 | T05 |
| `gateway/src/main/java/com/enterprise/kb/gateway/degradation/LocalFallbackService.java` | Python 不可用时生成确定性兜底答案（逐 token 事件）+ Python 可达性探测 | T05 |
| `gateway/src/main/java/com/enterprise/kb/gateway/service/ChatService.java` | 校验→缓存→中继/降级→回写缓存 的 SSE 编排核心 | T05 |
| `gateway/src/main/java/com/enterprise/kb/gateway/service/DocumentService.java` | 入库/检索/跳原文/Agent 调用的跨服务代理与校验 | T05 |
| `gateway/src/main/java/com/enterprise/kb/gateway/controller/ChatController.java` | I1 `POST /api/v1/chat/stream`（`Flux<ServerSentEvent>`） | T05 |
| `gateway/src/main/java/com/enterprise/kb/gateway/controller/ResourceController.java` | I2–I7：入库、检索、跳原文、Agent、健康检查（含 `/health` 别名） | T05 |

### 2.3 Python 服务 `agent/`（24）

| 相对路径 | 一句话职责 | 任务 |
|---|---|---|
| `agent/requirements.txt` | 基线依赖 + real 可选依赖分组（注释标注） | T01 |
| `agent/app/config.py` | `Settings`（`RAG_MODE`/providers/超时/凭据/日志）单例 + 结构化日志初始化 | T01 |
| `agent/app/main.py` | FastAPI 应用、lifespan 装配、异常处理器、内嵌健康检查路由 | T01 |
| `agent/app/security.py` | 校验 `X-Internal-Token`（常量时间比较），缺失/错误返回 401 | T02 |
| `agent/app/schemas.py` | 全部 Pydantic v2 请求/响应模型（internal API 契约） | T01 |
| `agent/app/core/ports.py` | 7 个抽象端口：`Embedding/VectorStore/Reranker/LLM/DocStore/TicketStore/AgentGraph` | T02 |
| `agent/app/core/models.py` | `Document/Chunk/Citation/RagResult/AgentState/ToolCall` dataclass、`ErrorCode` 枚举、ID 生成规则 | T02 |
| `agent/app/core/factory.py` | 按 `RAG_MODE` + `*_PROVIDER` 选择具体适配器实例，惰性导入可选库 | T02 |
| `agent/app/adapters/embedding.py` | `HashEmbedding`（基线 n-gram 哈希）+ `OpenAIEmbedding`（real） | T02 |
| `agent/app/adapters/vectorstore.py` | `MemoryVectorStore`（余弦相似度）+ `MilvusVectorStore`（real） | T02 |
| `agent/app/adapters/reranker.py` | `RuleReranker`（基线打分）+ `CrossEncoderReranker`（real 可选） | T02 |
| `agent/app/adapters/llm.py` | `MockLLM` 与 `OpenAIChatLLM` 的异步逐 token 生成器 + Function Calling schema 适配 | T02 |
| `agent/app/adapters/docstore.py` | `SQLiteDocStore`/`MySQLDocStore` + `MockTicketStore`/`MySQLTicketStore`（幂等 upsert） | T02 |
| `agent/app/parsing/parser.py` | 按扩展名分派 PDF/DOCX/MD/TXT 解析，产出带 locator 的文本段落 | T03 |
| `agent/app/parsing/chunker.py` | 512 字符（近似 token）/重叠 64 分块，生成 `chunkId` 与 locator | T03 |
| `agent/app/rag/pipeline.py` | `retrieve → rerank → context → stream generate`，产出 token 流与 citation 列表 | T03 |
| `agent/app/agent/graph.py` | `AgentState` + `RuleGraphAgent`（基线）/ `LangGraphAgent`（real），含重试恰 1 次与降级节点 | T04 |
| `agent/app/mcp/registry.py` | 扫描 YAML 声明、校验 JSON Schema、产出 MCP `tools/list`、支持热加载 | T04 |
| `agent/app/mcp/executor.py` | 按 `exec.type` 分发 internal/http/sql/mcp，统一超时与重试 | T04 |
| `agent/app/mcp/tools/retrieve.yaml` | 知识检索工具声明（内部能力 `rag.pipeline.retrieve`） | T04 |
| `agent/app/mcp/tools/db_query.yaml` | 只读数据库查询工具声明（SQL 白名单模板） | T04 |
| `agent/app/mcp/tools/ticket_create.yaml` | 工单创建工具声明（Mock/MySQL） | T04 |
| `agent/app/mcp/tools/echo_http.yaml` | **演示工具**：纯 HTTP 声明，用于 P0-07「只写声明即接入」计时验收 | T04 |
| `agent/app/api.py` | Python 内部 API：`/internal/*` 全部端点（流式/入库/检索/Agent/工具/健康） | T04 |

---

## 3. 数据结构与接口定义

### 3.1 类图（Mermaid）

```mermaid
classDiagram
    %% ===== Java Gateway =====
    class ApiController {
        +streamChat(req, sessionId, requestId) Flux~ServerSentEvent~
        +ingestDoc(req) Mono~IngestResponse~
        +retrieve(req) Mono~RetrieveResponse~
        +getChunk(docId, chunkId) Mono~ChunkResponse~
        +invokeAgent(req) Mono~AgentResponse~
        +issueToken(req) Mono~TokenResponse~
        +health() HealthView
    }
    class ChatService {
        -QaCache cache
        -AgentClient client
        -LocalFallbackService fallback
        +chat(req, sessionId, requestId) Flux~ServerSentEvent~
        -fromCache(CachedAnswer) Flux~ServerSentEvent~
        -onDownstreamError(Throwable) Flux~ServerSentEvent~
    }
    class DocumentService {
        -AgentClient client
        +ingest(req, requestId) Mono~IngestResponse~
        +retrieve(req, requestId) Mono~RetrieveResponse~
        +chunk(docId, chunkId, requestId) Mono~ChunkResponse~
        +invoke(req, requestId) Mono~AgentResponse~
    }
    class AgentClient {
        <<interface>>
        +streamChat(req, requestId) Flux~ChatEvent~
        +ingest(req, requestId) Mono~IngestResponse~
        +retrieve(req, requestId) Mono~RetrieveResponse~
        +chunk(docId, chunkId, requestId) Mono~ChunkResponse~
        +invoke(req, requestId) Mono~AgentResponse~
    }
    class AgentClientImpl {
        -WebClient webClient
        -String internalToken
        +streamChat(req, requestId) Flux~ChatEvent~
    }
    class QaCache {
        <<interface>>
        +get(key) CachedAnswer
        +put(key, value) void
    }
    class CacheKeyUtil {
        +normalize(String) String
        +key(String, int) String
    }
    class MemoryQaCache
    class RedisQaCache
    class LocalFallbackService {
        +fallbackEvents(question, code, requestId) Flux~ChatEvent~
        +isReachable() boolean
    }
    class AuthService {
        +issue(appId, secret) TokenResponse
        +verify(token) Claims
    }
    class AuthFilter {
        +filter(exchange, chain) Mono~Void~
    }
    class RateLimitService {
        +tryAcquire(appId) boolean
    }
    class RateLimitFilter {
        +filter(exchange, chain) Mono~Void~
    }
    class ApiTypes {
        <<enumeration>>
        ErrorCode
        +INVALID_PARAM
        +UNAUTHORIZED
        +FORBIDDEN
        +NOT_FOUND
        +RATE_LIMITED
        +INTERNAL
        +DEP_UNAVAILABLE
        +UNSUPPORTED_FORMAT
        +TIMEOUT
    }

    %% ===== Python Agent =====
    class Settings {
        +String ragMode
        +String embeddingProvider
        +String vectorStoreProvider
        +String rerankerProvider
        +String llmProvider
        +String docStoreProvider
        +int chunkSize
        +int chunkOverlap
        +int agentMaxRetries
    }
    class Ports {
        <<interface>>
        Embedding
        VectorStore
        Reranker
        LLM
        DocStore
        TicketStore
        AgentGraph
    }
    class Factory {
        +buildEmbedding(Settings) Embedding
        +buildVectorStore(Settings) VectorStore
        +buildReranker(Settings) Reranker
        +buildLLM(Settings) LLM
        +buildDocStore(Settings) DocStore
        +buildTicketStore(Settings) TicketStore
        +buildAgentGraph(Settings) AgentGraph
    }
    class Chunk {
        +String chunkId
        +String docId
        +String text
        +Locator locator
        +String contentHash
    }
    class Parser {
        +parse(bytes, filename) List~Document~
    }
    class Chunker {
        +chunk(Document, int, int) List~Chunk~
    }
    class RagPipeline {
        -VectorStore vectorStore
        -Embedding embedding
        -Reranker reranker
        -LLM llm
        +retrieve(query, topK) List~Chunk~
        +streamAnswer(query, chunks) AsyncIterator~Token~
    }
    class AgentGraph {
        <<interface>>
        +invoke(state) AgentResult
    }
    class RuleGraphAgent {
        +invoke(state) AgentResult
        -retryOnce(ToolCall) ToolResult
        -fallback(state) AgentResult
    }
    class LangGraphAgent {
        +invoke(state) AgentResult
    }
    class ToolRegistry {
        -Dict~String,ToolSpec~ specs
        +load(dir) void
        +reload() void
        +listSchemas() List~Dict~
        +get(name) ToolSpec
    }
    class ToolExecutor {
        -ToolRegistry registry
        +call(name, args, context) ToolResult
        -dispatchInternal(ToolSpec, args) ToolResult
        -dispatchHttp(ToolSpec, args) ToolResult
        -dispatchSql(ToolSpec, args) ToolResult
    }
    class InternalApi {
        +chat_stream(req) StreamingResponse
        +ingest(req) IngestResponse
        +retrieve(req) RetrieveResponse
        +get_chunk(docId, chunkId) ChunkResponse
        +agent_invoke(req) AgentResponse
        +tools_call(req) ToolResult
        +health() HealthView
    }

    %% ===== 关系 =====
    ApiController --> ChatService
    ApiController --> DocumentService
    ApiController --> AuthService
    ChatService --> QaCache
    ChatService --> AgentClient
    ChatService --> LocalFallbackService
    QaCache <|.. MemoryQaCache
    QaCache <|.. RedisQaCache
    QaCache ..> CacheKeyUtil
    AgentClient <|.. AgentClientImpl
    DocumentService --> AgentClient
    AuthFilter --> AuthService
    RateLimitFilter --> RateLimitService
    AgentClientImpl ..> InternalApi : HTTPS + X-Internal-Token

    InternalApi --> RagPipeline
    InternalApi --> Parser
    InternalApi --> Chunker
    InternalApi --> AgentGraph
    InternalApi --> ToolRegistry
    InternalApi --> ToolExecutor
    Factory ..> Ports
    RagPipeline --> Ports
    AgentGraph <|.. RuleGraphAgent
    AgentGraph <|.. LangGraphAgent
    AgentGraph --> ToolExecutor
    ToolExecutor --> ToolRegistry
    Chunker ..> Chunk
    Parser ..> Chunk
    ToolExecutor ..> RagPipeline : internal:rag.retrieve
```

### 3.2 核心 DTO / Schema

**I1 SSE 公共事件格式（Java 输出，每行一个 `event:` + `data:`）**

| event | data 结构 | 时机 |
|---|---|---|
| `token` | `{"delta":"…"}` | 每个生成 token 一次（真流式） |
| `citation` | `{"citationId":"doc_x#c0003","text":"…","source":"制度.pdf","locator":{"page":2,"offset":341}}` | 生成前/后按引用列表逐个发 |
| `done` | `{"answer":"完整答案","citationIds":["…"],"route":"retrieve","degraded":false,"cacheHit":false,"truncated":false,"clamped":false,"agentCallId":"…"}` | 且仅一次 |
| `error` | `{"code":"DEP_UNAVAILABLE","message":"知识库服务暂不可用，已降级"}` | 异常路径且无法降级时 |

**Python 内部 SSE**：与上述同构，但结束事件名为 `result`（携带完整 payload），由 Java 翻译为 `done` 并补 `cacheHit/truncated/clamped`。

**统一错误响应（非 SSE 接口）**

```json
{"code": "RATE_LIMITED", "message": "请求过于频繁，请稍后重试", "data": null}
```
HTTP 状态映射：`INVALID_PARAM`=400, `UNAUTHORIZED`=401, `FORBIDDEN`=403, `NOT_FOUND`=404, `RATE_LIMITED`=429, `INTERNAL`=500, `DEP_UNAVAILABLE`=503, `TIMEOUT`=504, `UNSUPPORTED_FORMAT`=400, 文件超限=413。

**核心请求体**

| 接口 | 字段 |
|---|---|
| I1 `ChatRequest` | `question: string(必填,≤2000)`, `sessionId: string(正则 `^sess_[0-9a-f]{16}$`)`, `topK?: int(默认5, 钳制[1,20])` |
| I2 `IngestRequest` | `docId?: string`, `text?: string`, `file?: multipart`, `meta?: {title, source}` |
| I3 `RetrieveRequest` | `query: string`, `topK: int` |
| I5 `AgentInvokeRequest` | `question: string`, `sessionId?: string` |
| I6 `TokenRequest` | `appId: string`, `secret: string` |

**响应体关键约束**：`citationIds` 正常作答时**非空**；`degraded=true` 时允许为空（本地兜底无真实段落）。`truncated/clamped` 仅在触发时置 true，否则 false。

### 3.3 MCP 工具声明格式（YAML → MCP `tools/list` 兼容）

```yaml
# agent/app/mcp/tools/retrieve.yaml
name: knowledge_retrieve
description: 从企业知识库检索与问题相关的段落，返回带引用 ID 的片段
inputSchema:                          # 直接映射为 MCP tools[].inputSchema
  type: object
  properties:
    query: {type: string, description: 检索问题}
    topK:  {type: integer, default: 5, minimum: 1, maximum: 20}
  required: [query]
exec:
  type: internal                      # internal | http | sql | mcp
  target: rag.pipeline.retrieve       # 内部能力表键；http 时为 URL，sql 时为模板
  timeoutMs: 3000
retry:
  maxAttempts: 2                      # 首次 + 恰好 1 次重试
  backoffMs: 200
```

```yaml
# agent/app/mcp/tools/echo_http.yaml —— P0-07 验收样本：新增此文件即接入，零代码改动
name: echo_http
description: 将消息回显到外部 HTTP 端点（通用 HTTP 工具，证明声明即接入）
inputSchema:
  type: object
  properties:
    message: {type: string}
  required: [message]
exec:
  type: http
  method: POST
  url: "http://127.0.0.1:9000/echo"   # 支持 ${ENV_VAR} 占位
  bodyTemplate: '{"msg":"${message}"}'
  timeoutMs: 2000
retry: {maxAttempts: 2, backoffMs: 200}
```

`ToolRegistry` 行为：启动时扫描 `agent/app/mcp/tools/*.yaml`；`POST /internal/tools/reload` 热加载；向 LLM 提供 `tools/list`；`ToolExecutor` 按 `exec.type` 分发。**新增工具不修改 `graph.py` / `executor.py`**。

> 安全：`exec.type=sql` 仅允许白名单前缀 `SELECT `，禁止多语句与 `;`，参数以绑定变量注入；`http` 仅允许 `http(s)://` 且目标主机在 `MCP_HTTP_ALLOWLIST` 内。

### 3.4 降级开关配置结构设计

```
RAG_MODE = memory | real        # 主开关，一处切换全局生效
    │
    ├─ 推导规则：*_PROVIDER=auto 时按主开关取值；显式设置则覆盖
    ▼
┌──────────────────────────────────────────────────────────────┐
│ 能力            memory(基线，零外部服务)      real(真实适配器)      │
├──────────────────────────────────────────────────────────────┤
│ Embedding       HashEmbedding(dim=256)     OpenAIEmbedding      │
│ VectorStore     MemoryVectorStore          MilvusVectorStore    │
│ Reranker        RuleReranker               CrossEncoder(可选)   │
│ LLM             MockLLM(逐 token)          OpenAIChatLLM(stream)│
│ DocStore        SQLiteDocStore             MySQLDocStore        │
│ TicketStore     MockTicketStore            MySQLTicketStore     │
│ AgentGraph      RuleGraphAgent             LangGraphAgent       │
│ Gateway Cache   MemoryQaCache              RedisQaCache         │
└──────────────────────────────────────────────────────────────┘
```

- 惰性导入：`factory.py` 中 `import pymilvus/langgraph/openai` 仅在实际选择 real 实现时执行，基线容器不安装这些包也可启动。
- Java 侧：`AppConfig` 的 Redis Bean 加 `@ConditionalOnProperty(name="gateway.cache-mode", havingValue="redis", matchIfMissing=false)`；默认 `memory`。
- 切换动作：修改 `.env` 中 `RAG_MODE` → `docker compose up -d`（或 `POST /internal/tools/reload` 仅热加载工具声明）→ `/health` 返回 `mode` 与 `adapters` 列表可核对。

---

## 4. 程序调用流程（时序图 Mermaid）

### 4.1 SSE 问答全链路（含缓存命中与 Python 不可用）

```mermaid
sequenceDiagram
    autonumber
    participant U as 客户端
    participant GW as Java网关 ChatController/ChatService
    participant FL as Auth/RateLimit Filter
    participant CA as QaCache
    participant PY as FastAPI /internal/chat/stream
    participant RG as RagPipeline+AgentGraph

    U->>GW: POST /api/v1/chat/stream (question, sessionId, topK)
    GW->>FL: 校验 accessToken + 令牌桶
    FL-->>GW: 通过(appId) / 401 / 429
    GW->>GW: 校验question、截断2000、钳制topK
    GW->>CA: get(qa:{sha256(norm+topK)})
    alt 缓存命中
        CA-->>GW: CachedAnswer
        GW-->>U: token* → citation* → done(cacheHit=true)
    else 未命中且 Python 可用
        GW->>PY: POST /internal/chat/stream (X-Internal-Token, X-Request-Id)
        PY->>PY: security.py 校验内网Token
        PY->>RG: 路由→检索→重排→流式生成
        loop 每个 token
            RG-->>PY: token(delta)
            PY-->>GW: SSE token
            GW-->>U: SSE token
        end
        RG-->>PY: citation[] + result(full)
        PY-->>GW: SSE citation* → result
        GW->>CA: put(key, answer)
        GW-->>U: SSE citation* → done(cacheHit=false, truncated, clamped)
    else Python 不可用 / 超时 / 熔断打开
        GW->>GW: LocalFallbackService.fallbackEvents()
        GW-->>U: token*(确定性兜底) → done(degraded=true, cacheHit=false)
    end
```

### 4.2 Agent 路由 + 重试恰 1 次 + 降级

```mermaid
sequenceDiagram
    autonumber
    participant GW as Java网关
    participant API as FastAPI /internal/agent/invoke
    participant REG as MCP ToolRegistry
    participant G as AgentGraph
    participant EX as ToolExecutor
    participant T as 工具(内部/HTTP/SQL)
    participant FB as 降级节点

    GW->>API: invoke(question, X-Internal-Token, X-Request-Id)
    API->>REG: listSchemas()
    REG-->>API: MCP tools/list (Function Calling schema)
    API->>G: AgentState(question, tools, requestId)
    G->>G: router: OpenAI Function Calling / 关键词规则(降级) 选工具
    G->>EX: call(toolName, args, context)
    EX->>T: 执行(带 timeoutMs)
    alt 执行成功
        T-->>EX: ToolResult(ok)
        EX-->>G: ToolResult
        G-->>API: route + result + degraded=false
    else 首次失败/超时
        T-->>EX: ToolError
        EX-->>G: ToolError
        G->>G: retryCount = 1 (上限 AGENT_MAX_RETRIES=1)
        G->>EX: 重试一次(同 requestId 幂等)
        alt 重试成功
            EX-->>G: ToolResult(ok)
            G-->>API: route + result + degraded=false
        else 重试仍失败
            G->>FB: 进入降级节点
            FB-->>G: fallbackResult + degraded=true
            G-->>API: route + result + degraded=true
        end
    end
    API-->>GW: AgentResponse(route, result, degraded, retryCount)
```

### 4.3 文档入库（幂等）

```mermaid
sequenceDiagram
    autonumber
    participant A as 管理员
    participant GW as Java网关
    participant API as FastAPI /internal/ingest
    participant P as Parser
    participant C as Chunker
    participant E as Embedding
    participant V as VectorStore
    participant D as DocStore

    A->>GW: POST /api/v1/docs/ingest (file/text, docId?, meta?)
    GW->>GW: 白名单/大小(≤20MB)/内网Token/X-Request-Id
    GW->>API: POST /internal/ingest
    API->>P: parse(bytes, filename) -> Document(locator[])
    P-->>API: 文本段落(页码/偏移)
    API->>C: chunk(doc, 512, 64) -> Chunk[]
    C-->>API: chunkId=docId#c000n, locator
    API->>D: exists(docId) + 内容哈希比对
    alt 已存在且哈希相同(并发/重复)
        D-->>API: existing
        API-->>GW: docId, chunkCount(原值), duplicate=true
    else 新文档或内容已变更
        API->>E: embed(texts) -> vectors
        E-->>API: vectors
        API->>V: upsert(docId, chunks, vectors) 先删旧再写
        API->>D: save(docId, chunks, meta, contentHash) 幂等 upsert
        V-->>API: ok
        D-->>API: ok
        API-->>GW: docId, chunkCount, duplicate=false
    end
    GW-->>A: 200 {docId, chunkCount, duplicate, results[]}
```

### 4.4 降级切换与故障注入

```mermaid
sequenceDiagram
    autonumber
    participant O as 运维
    participant CFG as 环境变量 RAG_MODE
    participant PY as Python factory.py
    participant JV as Java AppConfig/FallbackManager
    participant H as /actuator/health 与 /health
    participant U as 客户端

    O->>CFG: RAG_MODE=memory (清空外部凭据)
    CFG->>PY: 读取主开关
    PY->>PY: 装配 hash/memory/rule/mock/sqlite/ruleGraph
    CFG->>JV: 读取主开关 → cache-mode=memory
    JV->>JV: MemoryQaCache + LocalFallbackService 就绪
    PY-->>H: /health {status:UP, mode:memory, adapters:[...]}
    JV-->>H: /actuator/health {status:UP, details.kbAgent.reachable:true}
    Note over H: 停止 Python 后 reachable=false 但 overall 仍 UP（决策 A7）
    U->>JV: chat/stream
    JV->>PY: WebClient 调用
    PY-->>JV: 连接拒绝 / 超时
    JV->>JV: CircuitBreaker 打开 → LocalFallbackService
    JV-->>U: token* → done(degraded=true, citationIds=[])
    O->>CFG: RAG_MODE=real (补齐凭据) 并重启
    CFG->>PY: 装配 openai/milvus/mysql/langgraph
    CFG->>JV: RedisQaCache 就绪
    PY-->>H: /health {mode:real, adapters:[milvus,redis,mysql,...]}
```

---

## 5. 有序任务列表（工程师批量编码清单）

> 5 个任务，T01 为基础设施；任务内文件可并行写；出口均为**可判定**命令/断言。

### T01 — 项目基础设施与双服务骨架

- **依赖**：无
- **源文件**（15）：`docker-compose.yml`, `.env.example`, `gateway/pom.xml`, `gateway/src/main/resources/application.yml`, `GatewayApplication.java`, `GatewayProperties.java`, `AppConfig.java`, `ChatDtos.java`, `DocumentDtos.java`, `AgentDtos.java`, `AgentClient.java`（接口）, `agent/requirements.txt`, `agent/app/config.py`, `agent/app/main.py`, `agent/app/schemas.py`
- **实现要点**：Compose 默认只起两服务，real 组件置于 profile；Spring AI BOM 版本 1.0.0 与 Boot 3.4.5 对齐；`Settings` 从 env 读取并提供 `mode` 属性；FastAPI lifespan 中先不装配适配器（T02 补）。
- **验收点（可判定）**：
  1. `docker compose config` 无语法错误且默认 profiles 仅含 `kb-gateway`/`kb-agent`；
  2. `mvn -f gateway/pom.xml -q compile` 成功；
  3. `python -c "import app.config, app.main, app.schemas"` 成功（仅装基线依赖）；
  4. 空外部凭据下两进程均可启动且 `/health` 返回 200。

### T02 — 通用契约与降级抽象层（双语言）

- **依赖**：T01
- **源文件**（19）：Java `ApiTypes.java`, `GlobalExceptionHandler.java`, `AuthService.java`, `AuthFilter.java`, `AuthController.java`, `RateLimitService.java`, `RateLimitFilter.java`, `QaCache.java`, `MemoryQaCache.java`, `RedisQaCache.java`；Python `security.py`, `core/ports.py`, `core/models.py`, `core/factory.py`, `adapters/embedding.py`, `adapters/vectorstore.py`, `adapters/reranker.py`, `adapters/llm.py`, `adapters/docstore.py`
- **实现要点**：7 个端口接口齐全；`factory.build_*` 在 memory 模式不 import 任何可选库；`CacheKeyUtil` 实现 NFKC 归一化；错误码两端字符串一致；AuthFilter 白名单仅 I6/I7。
- **验收点（可判定）**：
  1. `RAG_MODE=memory` 且**卸载** pymilvus/langgraph/openai/sqlalchemy 时 `python -c "from app.core.factory import build_all; build_all()"` 成功且返回 7 个 Memory/Hash/Rule/Mock 实例；
  2. `curl` 无 token 访问 `/api/v1/chat/stream` 返回 401；错误凭据访问 I6 返回 401；
  3. 60 次/分钟阈值下第 61 次请求返回 429 且 `code=RATE_LIMITED`；
  4. `HashEmbedding.embed("A")` 两次结果字节级一致（确定性）。

### T03 — Python 解析 / 分块 / RAG 链路

- **依赖**：T01, T02
- **源文件**（3）：`parsing/parser.py`, `parsing/chunker.py`, `rag/pipeline.py`
- **实现要点**：chunk 512/重叠 64；`chunkId` 格式严格 `{docId}#c{NNNN}`；`RagPipeline.retrieve` 返回按 score 降序且 ≤topK；`streamAnswer` 逐 token yield；reranker 打分公式如 §1.2。
- **验收点（可判定）**：
  1. 一段 2000 字符中文文本入库后 `chunkCount ≥ 5` 且相邻 chunk 重叠 64 字符；
  2. 凭 `docId#c0001` 调 I4 返回文本与原文对应子串完全一致；
  3. `POST /internal/chat/stream` 的 SSE `token` 事件数 **≥ 5**（证明非一次返回），`result.citationIds` 非空。

### T04 — Python Agent 编排与 MCP 工具注册

- **依赖**：T01, T02, T03
- **源文件**（8）：`agent/graph.py`, `mcp/registry.py`, `mcp/executor.py`, `mcp/tools/retrieve.yaml`, `mcp/tools/db_query.yaml`, `mcp/tools/ticket_create.yaml`, `mcp/tools/echo_http.yaml`, `api.py`
- **实现要点**：memory 用 `RuleGraphAgent`、real 用 `LangGraphAgent`，两者共享 `AgentState` 与重试/降级语义；重试计数**恰为 1**；`ToolRegistry.reload()` 不改代码即可加载新声明；Python 侧所有 `/internal/*` 必须过 `security.py`。
- **验收点（可判定）**：
  1. 三类意图样本（知识/DB/工单）路由准确率 100%（给定标注样本）；
  2. 注入工具失败后断言 `retryCount == 1` 且响应 `degraded=true`；
  3. 仅新增 `echo_http.yaml` 并 `POST /internal/tools/reload` 后，`tools/list` 包含 `echo_http` 且可调用，耗时 ≤10 分钟；
  4. 无 `X-Internal-Token` 访问任一 `/internal/*` 返回 401。

### T05 — Java 网关集成与端到端联调

- **依赖**：T01, T02（编码可并行；联调需 T03/T04 产出）
- **源文件**（6）：`AgentClientImpl.java`, `LocalFallbackService.java`, `ChatService.java`, `DocumentService.java`, `ChatController.java`, `ResourceController.java`（+ 端到端联调验证）
- **实现要点**：`WebClient.bodyToFlux(ChatEvent.class)` 逐事件中继；缓存命中短路不发跨服务调用；Python 不可用时 CircuitBreaker 触发兜底且 health overall 仍 UP；`/health` details 展示 `kbAgent.reachable=false`。
- **验收点（可判定）**：
  1. 首字 SSE 事件 P50 ≤1.2s，端到端 `done` ≤3.5s（基线模式，本地测试）；
  2. 相同问题二次请求返回 `cacheHit=true` 且 Python 访问日志中检索调用次数**未增加**；
  3. `docker compose stop kb-agent` 后 `/actuator/health` 仍 `{"status":"UP"}`，问答返回 `degraded=true` 且**非 500**；
  4. `docker compose up -d` 后 I1–I7 全部按 PRD 验收标准通过，`done.citationIds` 非空且 I4 可跳原文。

### 5.1 需求 → 设计 → 任务追溯矩阵

| PRD 需求 | 设计落点 | 任务 |
|---|---|---|
| P0-01 双服务/SSE/鉴权/限流/内网Token | §1.3, §3.1, §4.1 | T01, T02, T05 |
| P0-02 服务隔离 | §1.1 D3, §1.4 A7, §4.4 | T02, T05 |
| P0-03 分块与幂等 | §3.1 Chunker, §4.3 | T03 |
| P0-04 RAG + 引用 | §3.1 RagPipeline, §4.1 | T03, T05 |
| P0-05 Redis 缓存 | §1.4 A8, §3.4 | T02, T05 |
| P0-06 LangGraph + 重试1次 | §3.1 AgentGraph, §4.2 | T04 |
| P0-07 MCP 声明即接入 | §3.3, §4.2 | T04 |
| P0-08 双模式开关 | §1.5, §3.4, §4.4 | T01, T02 |
| P0-09 Compose 一键 | §2.1 | T01, T05 |
| P0-10 契约与错误码 | §3.2, §7 | T02, T05 |
| G1–G5 度量 | §1.5, §5 验收点 | T03–T05 |

### 5.2 任务依赖图

```mermaid
graph LR
    T01[T01 基础设施与骨架] --> T02[T02 契约与降级抽象]
    T02 --> T03[T03 解析/分块/RAG]
    T02 --> T04[T04 Agent与MCP]
    T03 --> T04
    T02 --> T05[T05 网关集成与联调]
    T04 -.联调.-> T05
    T03 -.联调.-> T05
```

---

## 6. 依赖包清单

### 6.1 Java `gateway/pom.xml`

| 依赖 | 版本 | 用途 | 类别 |
|---|---|---|---|
| `org.springframework.boot:spring-boot-starter-webflux` | 3.4.5 | SSE 与流式中继 | 基线 |
| `org.springframework.boot:spring-boot-starter-security` | 3.4.5 | 鉴权过滤器链 | 基线 |
| `org.springframework.boot:spring-boot-starter-actuator` | 3.4.5 | 健康检查 | 基线 |
| `io.github.resilience4j:resilience4j-spring-boot3` | 2.3.0 | 熔断/超时/降级 | 基线 |
| `org.springframework.boot:spring-boot-starter-validation` | 3.4.5 | 参数校验 | 基线 |
| `org.springframework.ai:spring-ai-bom` (import) | 1.0.0 | AI 抽象预留（A6） | 基线 |
| `org.springframework.ai:spring-ai-client-chat` | 1.0.0 | ChatClient 类型 | 基线 |
| `org.projectlombok:lombok` | 1.18.36 | DTO 样板 | 基线 |
| `org.springframework.boot:spring-boot-starter-data-redis` | 3.4.5 | real 模式缓存 | **可选** |

### 6.2 Python `agent/requirements.txt`

```txt
# ===== 基线：零外部服务依赖，开箱即跑 =====
fastapi==0.115.6
uvicorn[standard]==0.34.0
pydantic==2.9.2
httpx==0.27.2
PyYAML==6.0.2

# ===== 可选：真实适配器（RAG_MODE=real 时安装，缺失时基线自动降级） =====
langgraph==0.2.60          # LangGraphAgent
openai==1.54.4             # OpenAI-compatible LLM/Embedding
pymilvus==2.5.5            # Milvus 向量库
SQLAlchemy==2.0.36         # MySQL 元数据/工单
pymysql==1.1.1             # MySQL 驱动
pypdf==5.1.0               # PDF 解析
python-docx==1.1.2         # DOCX 解析
sentence-transformers==3.3.1  # Cross-Encoder 重排（可选升级）
```

> 基线安装命令：`pip install fastapi uvicorn pydantic httpx PyYAML`（5 个包，无模型/无外部服务）。real 模式：`pip install -r requirements.txt` 并补齐凭据。

---

## 7. 共享知识（跨文件强约定）

### 7.1 命名规范

- Java 包根：`com.enterprise.kb.gateway`；类大驼峰，方法小驼峰，常量全大写下划线。
- Python 模块/包小写下划线；类大驼峰；异步生成函数名以 `stream_` 开头。
- 配置环境变量全大写下划线；项目标识 `enterprise_kb_agent`（snake_case）用于容器名前缀/索引前缀。

### 7.2 错误码常量（两端字符串必须一致）

| code | HTTP | 触发 |
|---|---|---|
| `INVALID_PARAM` | 400 | 空 question / 非法 sessionId / 非法 topK / 非法控制字符 |
| `UNSUPPORTED_FORMAT` | 400 | 文件不在白名单 |
| `UNAUTHORIZED` | 401 | 缺失/过期/签名错 Token（含内网 Token） |
| `FORBIDDEN` | 403 | 越权访问知识库 |
| `NOT_FOUND` | 404 | 引用 ID 无效 |
| `RATE_LIMITED` | 429 | 令牌桶耗尽 |
| `INTERNAL` | 500 | 未预期异常 |
| `DEP_UNAVAILABLE` | 503 | 依赖不可用且无降级路径 |
| `TIMEOUT` | 504 | 对端完全无响应 |

### 7.3 降级接口抽象（必须遵守）

- 核心层只依赖 `core/ports.py` 的 7 个端口；**禁止**在 `rag/`、`agent/`、`api.py` 中直接 `import pymilvus/openai/langgraph/sqlalchemy`。
- 可选库 import 必须包在工厂方法的 `try/except ImportError` 内，缺失时回退 Memory 实现并打日志 `fallback_reason="missing_dependency"`。
- Java 侧同理：`RedisQaCache` 仅由 `@ConditionalOnProperty` 装配，默认不创建。

### 7.4 日志与追踪字段

所有日志为 JSON 结构化，必含字段：

| 字段 | 来源 | 说明 |
|---|---|---|
| `requestId` | Java 生成 `req_{uuid4hex}`，经 `X-Request-Id` 透传 | 全链路追踪主键 |
| `sessionId` | 客户端 | 会话标识 |
| `docId` / `chunkIds` | 入库/回答 | 资源定位 |
| `mode` | `RAG_MODE` | `memory` / `real` |
| `degraded` / `cacheHit` / `route` | 应答 | 降级与缓存标记 |
| `toolName` / `retryCount` | Agent | 工具观测 |
| `latencyMs` / `errorCode` | 两端 | 性能与错误 |

### 7.5 ID 生成规则

| ID | 规则 | 示例 |
|---|---|---|
| `docId` | 客户端显式指定；否则 `doc_{uuid4hex[:12]}` | `doc_3f9a2b1c8d4e` |
| `chunkId` / `citationId` | `{docId}#c{index:04d}`，index 从 0 起 | `doc_3f9a2b1c8d4e#c0003` |
| `sessionId` | `sess_{uuid4hex[:16]}`，正则 `^sess_[0-9a-f]{16}$` | `sess_a1b2c3d4e5f60718` |
| `requestId` / `agentCallId` | `req_{uuid4hex}` | `req_9c8e...` |
| 缓存键 | `qa:{sha256(NFKC(lower(strip_punct(question)))+"|"+topK)}` | `qa:7d3f...` |

### 7.6 HTTP 头约定

| 头 | 方向 | 值 |
|---|---|---|
| `Authorization` | 客户端→Java | `Bearer {accessToken}` |
| `X-Internal-Token` | Java→Python | 环境变量 `INTERNAL_TOKEN`，缺失/错误 → 401 |
| `X-Request-Id` | 双向 | 追踪 ID |
| `X-Mode` | Python→Java（可选） | `memory`/`real`，用于日志核对 |

### 7.7 响应包裹

- 非 SSE 接口统一 `{code, data, message}`；SSE 接口不包裹，按 `event/data` 行协议。
- 所有日期时间用 ISO 8601 UTC 字符串；分数字 `[0,1]` 保留 4 位小数；答案 token 增量不做任何缓冲聚合。

---

## 8. 待明确事项（附默认假设，不阻塞）

> 与 PRD §8 对齐，本文补充架构侧默认口径。

| # | 问题 | 默认假设（执行口径） | 影响 | 撤销条件 |
|---|---|---|---|---|
| U1 | Java 侧是否需要独立真实生成能力 | 否；Python 完全不可用时用确定性兜底答案 + `degraded=true`（A6） | 影响极端故障下的答案质量 | 要求 Python 全挂仍产出真实 RAG 答案 |
| U2 | 缓存命中时是否仍需发 citation 事件 | 是；从缓存的 `citationIds` 重建 citation 事件，保证前端行为一致 | 缓存体需存 citation 明细 | 前端允许无 citation 的缓存响应 |
| U3 | 分块 token 计数口径 | 中文按 1 字符 ≈ 1 token；英文按 4 字符 ≈ 1 token（近似换算，PRD Q5） | 512/64 为近似值，验收用 ±tol | 指定 tiktoken 等精确口径 |
| U4 | DB 查询工具的数据源 | SQLite/MySQL 示例表 `kb_demo.employees`，仅白名单 `SELECT` 模板（PRD Q3） | 真实业务库需另配表结构 | 提供具体业务表 |
| U5 | 工单落点 | 本地 `tickets` 表 Mock 落库，回写 `ticketId`（PRD Q4） | 不接 Jira/禅道 | 提供外部工单凭据 |
| U6 | 限流存储 | 单机内存令牌桶；Docker Compose 单副本足够（PRD Q6） | 多副本需换 Redis 令牌桶 | 部署到 K8s 多副本 |
| U7 | 3000+ 页验证 | 合成文档切块压测，`chunkCount` 与耗时可观测（PRD Q7） | 不承诺真实语料指标 | 用户提供标注集 |
| U8 | PDF/DOCX 可选库未安装 | 对应格式返回 `UNSUPPORTED_FORMAT`，TXT/MD 始终可用 | 基线容器功能受限但可启动 | 要求基线全格式可用 |

> 局限声明：memory 模式的哈希向量无语义召回能力，其命中率不代表 real 模式质量；所有性能/准确率指标均基于约定测试集口径，非生产 SLA。
