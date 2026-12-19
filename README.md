# KB Agent · 企业知识库智能问答平台

**面向企业内部制度、手册与 FAQ 的 RAG 问答系统。Java 网关管鉴权和流式输出，Python 服务管解析、检索与 Agent 编排，两侧用内网 Token 隔离。**

[![CI](https://github.com/YANLEI0817/kb-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/YANLEI0817/kb-agent/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-2ea44f.svg)](LICENSE)
[![Java](https://img.shields.io/badge/Java-17-orange.svg)](gateway/pom.xml)
[![Spring Boot](https://img.shields.io/badge/Spring%20Boot-3.4.5-6DB33F.svg)](gateway/pom.xml)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](agent/requirements.txt)
[![Tests](https://img.shields.io/badge/tests-71%20passed-brightgreen.svg)](docs/TEST_REPORT_INCREMENT.md)
[![RAG](https://img.shields.io/badge/RAG-Milvus%20%7C%20LangGraph-00A3E0.svg)](docs/DESIGN.md)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

<details>
<summary><b>English summary</b></summary>

**KB Agent** is a two-service RAG platform for enterprise knowledge-base Q&A.

A Spring Boot gateway handles auth, rate limiting, caching and SSE relay. A FastAPI service handles document parsing, 512/64 chunking, vector recall, reranking and LangGraph agent orchestration. The two communicate over an internal token, so an AI-side outage degrades the answer instead of breaking the gateway.

Every answer carries a `citationId` that maps back to the source page, paragraph and character range. `RAG_MODE=memory` runs the full pipeline with no Milvus, no Redis, no MySQL and no API key. There are 71 integration tests and a 215-item evaluation set, and the metrics that missed their target are reported as measured, with attributions.

```bash
git clone https://github.com/YANLEI0817/kb-agent.git && cd kb-agent
cp .env.example .env && docker compose up -d --build
```

See [快速开始](#快速开始) for the local setup, or [使用示例](#使用示例) for the API walkthrough.

</details>

- **零依赖起步**：`RAG_MODE=memory` 下不需要 Milvus、Redis、MySQL，也不需要任何 API Key，克隆下来就能跑通全链路
- **答案必须能追溯**：每个返回片段带 `citationId`（形如 `policy#c0003`），可跳回原文页码、段落与字符区间
- **AI 侧故障不扩散**：Python 服务宕机时，网关照样返回 200 + `degraded=true`，主业务不跟着挂
- **新增工具只写 YAML**：按 MCP 协议声明式接入内部系统，`POST /internal/tools/reload` 热加载，不改代码

---

## 目录

- [项目简介](#项目简介)
- [为什么值得看](#为什么值得看)
- [关键特性](#关键特性)
- [效果展示](#效果展示)
- [系统架构](#系统架构)
- [快速开始](#快速开始)
- [使用示例](#使用示例)
- [评测结果](#评测结果)
- [技术栈](#技术栈)
- [项目结构](#项目结构)
- [关键设计取舍](#关键设计取舍)
- [常见问题](#常见问题)
- [路线图](#路线图)
- [贡献指南](#贡献指南)
- [许可证](#许可证)

---

## 项目简介

企业里的知识大多躺在 PDF 制度文件、Word 操作手册、历史工单和一堆 FAQ 表格里。员工想查"年假能结转吗"，要么翻文档，要么问 HR，要么在群里等回复。这件事的难点从来不是"模型能不能说人话"，而是三个具体的工程问题：

1. 答出来的内容，员工凭什么信？所以要能点回原文。
2. 查一次要多久？所以要走流式，首字时间要压到秒级。
3. 大模型服务抖一下，整个系统是不是就崩了？所以要把 AI 能力放在可降级的边界后面。

这个项目就是围绕这三件事搭的。上游是统一的问答接口（SSE 流式），中间是检索增强生成链路（分块、向量召回、重排、生成），下游是三类工具（知识检索、数据库查询、工单创建）。答案强制带引用，引用能跳回原文，工具通过声明接入。

**项目定位**：可运行、可评测、可替换的 RAG 平台骨架。它不是开箱即用的商业产品，而是一份把"企业级"那几个字落到代码里的参考实现。

## 为什么值得看

**双服务拆分不是因为流行，是因为故障域不同。**
网关用 Spring WebFlux 做非阻塞中继，负责鉴权、限流、缓存、SSE 转发；Python 服务负责解析、向量化、检索、Agent 编排。两边只通过一条内网 HTTP 通道通信，带 `X-Internal-Token`。Python 挂了，网关的鉴权和缓存照常工作，问答降级而不是报错。反过来，换掉整条 AI 链路也不影响前端契约。

**缓存放在网关，让"命中"这件事可以被证明。**
如果缓存做在 Python 侧，你很难说清一次请求到底有没有真的省掉检索。放在网关，命中时直接短路，Python 的检索调用数不增加，`cacheHit=true` 是一个可观测、可断言的事实。测试里就是这么验的。

**同一个接口，两套实现，靠端口抽象切换。**
`Embedding / VectorStore / Reranker / LLM / DocStore / TicketStore / AgentGraph` 七个端口，各有真实适配器和降级适配器。`RAG_MODE=memory|real` 一个开关切换，工厂按需惰性导入。好处很实际：CI 里不需要跑 Milvus，本地开发不需要 API Key，而生产环境不需要改一行业务代码。

**指标不凑数。**
评测集是 215 条带标注的问题，结论写在[评测结果](#评测结果)里。达标的报达标，没达标的（跨文档命中率、token 降幅）明确写出来并给归因，没有剔除样本，也没有换口径。

## 关键特性

### 检索链路

- 分块 512 token、重叠 64 token，滑窗切分并按多文档累计偏移，保证 `chunkId` 全局唯一
- Milvus 向量召回，`bounded_k = topK × 4` 扩大候选池后再重排，避免 Top-K 直接截断掉真正相关的段落
- 重排支持 Cross-Encoder（real）与规则打分（memory）两种实现，接口一致
- 缓存键为 `qa:sha256(NFKC(小写、去标点(问题)) + "|" + topK)`，同一问题不同 topK 不会误命中
- Top-K 越界时钳制并回传 `clamped=true`，不静默改参

### Agent 编排

- LangGraph 状态图编排，工具通过 Function Calling 的 JSON Schema 声明
- 三类路由：知识检索、数据库查询、工单创建
- 意图置信度打分 `conf = 0.20 + 0.80 × (1 - e^(-Σw))`，上限 0.98；低于阈值时转人工话术而不是硬答
- 路由错误可以回到检索阶段重试（`rerouteCount`），总尝试次数硬上限 4，超限降级
- 工具调用失败重试 1 次，仍失败则整体降级，`retryCount` 如实回传

### 工具接入（MCP）

- `agent/app/mcp/tools/*.yaml` 里写声明，`exec.type` 支持 `internal` / `http` / `sql` / `mcp` 四种分发
- 内置四个示例工具：`knowledge_retrieve`、`db_query`、`ticket_create`、`echo_http`
- `GET /internal/tools/list` 查看已注册工具，`POST /internal/tools/reload` 热加载，不用重启
- `db_query` 只允许白名单 SELECT，参数走校验，不接受拼接 SQL

### 稳定性与降级

- Resilience4j 熔断 + 超时（连接 500ms、响应 3000ms），慢调用不拖垮网关线程
- Python 不可用时 `/actuator/health` 总体仍为 `UP`，`details.kbAgent.reachable=false` 如实标注
- 单机令牌桶限流，容量 60、每秒补 1，超限返回 429 + `RATE_LIMITED`
- 上传超限返回 413，格式不支持返回 400，路径不存在返回 404，都有独立处理器，不会被兜底吞成 500
- 有界并发闸 `ConcurrencyGate` + 内存监控 `MemoryMonitor`，超阈值时排队或快速失败，不无限堆内存

### 文档解析

- 支持 TXT / MD / PDF / DOCX，PDF 走 pdfplumber 优先、pypdf 回退的双引擎
- 按 50 页分批处理，单批失败不拖垮整篇，结果标 `partial=true` 并给出失败批次
- 表格按行粒度结构化，locator 记录 `page / table / row / col`，跳回原文能精确到单元格
- 扫描件无文本层时降级为"跳过该页 + `ocr_unavailable` 告警"，不抛异常打断入库

### 可评测

- `eval/` 下是一条完整流水线：生成语料 → 构造标注 → 校验标注 → 跑评测 → 对比 token 消耗
- 215 条标注覆盖普通问答、表格问答、跨文档问答三类
- 产出 `report.json` / `report.md` / `token_compare.*`，指标可复现

## 效果展示

桌面端和手机端都可以从「智能问答」开始。选择推荐问题后可继续编辑，点击回答中的来源即可查看原文。

<p>
  <img src="docs/images/kb-desktop.png" width="75%" alt="KB Agent 桌面端，左侧导航、提问框与推荐问题" />
  <img src="docs/images/kb-mobile.png" width="21.66%" alt="KB Agent 手机端，折叠菜单与纵向排列的推荐问题" />
</p>

以下输出来自本机 memory 模式的真实运行记录（2026 年 12 月 11 日），不是手写示意。

**一次流式问答的原始 SSE 报文**（引用事件先到，随后逐 token 推送，最后补 `done` 载荷）：

```text
$ curl -N -X POST http://127.0.0.1:8080/api/v1/chat/stream \
    -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"question":"年假有几天？","sessionId":"sess_a1b2c3d4e5f60718","topK":3}'

event:citation
data:{"citationId":"demo-policy#c0001","text":"第一条 入职满一年不满十年的员工，每年享受带薪年假五天。...",
"source":"inline-text","locator":{"page":1,"offset":8,"paragraph":1,"start":0,"end":116,"ocr":false}}

event:citation
data:{"citationId":"demo-policy#c0000","text":"员工年假制度","source":"inline-text",
"locator":{"page":1,"offset":0,"paragraph":0,"start":0,"end":6,"ocr":false}}

event:token
data:{"delta":"根据知识库检索结果，"}

event:token
data:{"delta":"针对问题「年假有几天？"}

event:token
data:{"delta":"」的回答如下："}

...

event:done
data:{"answer":"...","citationIds":["demo-policy#c0001","demo-policy#c0000","demo-policy#c0003"],
"route":"retrieve","degraded":false,"cacheHit":false,"truncated":false,"clamped":false,
"agentCallId":"req_4e098082c3a44c6bbe6436aa3970bcd8"}
```

本次实际统计：`citation` 3 个、`token` 54 个、`done` 1 个，共 174 行报文。

> **关于答案文本**：memory 模式下的 LLM 是模板拼接的占位实现，只负责把引用拼成人话，用来跑通协议链路。接上真实模型（`RAG_MODE=real`）后，协议和事件结构完全不变，变的只有 `answer` 的质量。这是刻意的取舍，不是没做完。详见[常见问题](#常见问题)。

**同一问题再问一次，网关直接短路**：

```json
{"route": "retrieve", "degraded": false, "cacheHit": true, "truncated": false, "clamped": false}
```

**Python 侧故障时，网关不报 5xx**（测试用例 `test_zz1_degradation` 覆盖）：

```text
GET /actuator/health
{"status":"UP",
 "components":{"kbAgent":{"status":"UP","details":{"reachable":false,"status":"DOWN"}}, ...}}

POST /api/v1/chat/stream
{"degraded": true, "route": "local_fallback", ...}
```

**引用跳回原文**：

```text
GET /api/v1/docs/demo-policy/chunks/demo-policy%23c0001
{"code":"OK","data":{"chunkId":"demo-policy#c0001","docId":"demo-policy",
"text":"第一条 入职满一年不满十年的员工，每年享受带薪年假五天。...",
"locator":{"page":1,"offset":8,"paragraph":1,"start":0,"end":116},"score":0.9968}}
```

## 系统架构

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 30, "rankSpacing": 38}}}%%
flowchart TB
    C["客户端"]
    subgraph S1[" "]
        G1["鉴权"]
        G2["限流"]
        G3["缓存"]
        G4["SSE 编排"]
        G5["降级兜底"]
        G1 --> G2 --> G3 --> G4
        G4 --> G5
        T1["网关 8080"]:::layer
    end
    subgraph S2[" "]
        A1["解析"]
        A2["分块 512/64"]
        A3["向量化"]
        A4["召回"]
        A5["重排"]
        A6["Agent 编排"]
        A7["MCP 工具"]
        A1 --> A2 --> A3 --> A4 --> A5 --> A6
        A6 --> A7
        T2["AI 服务 8001"]:::layer
    end
    C -->|"Bearer Token"| G1
    G4 -->|"内网 Token"| A1
    classDef layer fill:#fff8e1,stroke:#d9a406,stroke-width:1px,font-weight:bold
```

图中只画了主链路。`RAG_MODE=real` 时，缓存接 Redis、召回接 Milvus、元数据与工单接 MySQL、生成接 LLM API；memory 模式下这几个位置换成内存实现，调用链形状不变。

一次提问的完整时序：

```mermaid
sequenceDiagram
    autonumber
    participant C as 客户端
    participant G as kb-gateway
    participant A as kb-agent

    C->>G: POST /api/v1/chat/stream
    G->>G: 鉴权 → 限流 → 缓存查找
    alt 缓存命中
        G-->>C: citation* → token* → done(cacheHit=true)
    else 缓存未命中
        G->>A: POST /internal/chat/stream
        A->>A: 召回 → 重排 → Agent 路由 → 生成
        A-->>G: 逐事件回传
        G-->>C: SSE 中继 + 补 done 载荷
    end
    Note over G,A: Python 超时或熔断时<br/>返回 degraded=true 而非 5xx
```

详细设计见 [docs/DESIGN.md](docs/DESIGN.md)，产品需求见 [docs/PRD.md](docs/PRD.md)，测试结论见 [docs/TEST_REPORT.md](docs/TEST_REPORT.md) 与 [docs/TEST_REPORT_INCREMENT.md](docs/TEST_REPORT_INCREMENT.md)。

## 快速开始

### 方式一：Docker Compose（推荐）

```bash
git clone https://github.com/YANLEI0817/kb-agent.git
cd kb-agent
cp .env.example .env          # 本地跑可直接用默认值
docker compose up -d --build  # 只起 gateway + agent，零外部依赖
```

启用真实组件（Milvus / Redis / MySQL）：

```bash
RAG_MODE=real docker compose --profile real up -d --build
```

> 本机开发环境没有 Docker 守护进程，编排文件只做了 `docker compose config` 语法校验，容器级启动建议在 Docker 可用环境复验。

### 方式二：本地跑（memory 模式）

**前置**：JDK 17+、Maven 3.9+、Python 3.11+。不需要 Milvus、Redis、MySQL，也不需要 API Key。

```bash
# 1) Python 依赖：memory 模式只需 6 个基础包
cd agent
python -m pip install fastapi uvicorn pydantic httpx PyYAML python-multipart
#    需要 PDF/DOCX 解析再补：pdfplumber pypdf psutil python-docx
#    需要真实适配器（Milvus / OpenAI / LangGraph）时：pip install -r requirements.txt

# 2) 构建网关
cd ../gateway
mvn -B -DskipTests package        # 产物 target/kb-gateway.jar

# 3) 终端 A：启动 Python 服务
cd ../agent
RAG_MODE=memory INTERNAL_TOKEN=change-me-internal-token \
python -m uvicorn app.main:app --port 8001

# 4) 终端 B：启动 Java 网关
cd gateway
RAG_MODE=memory \
INTERNAL_TOKEN=change-me-internal-token \
AUTH_SECRET=change-me-auth-secret \
APP_ID=demo-app APP_SECRET=demo-secret-change-me \
AGENT_BASE_URL=http://127.0.0.1:8001 \
java -jar target/kb-gateway.jar --server.port=8080
```

> **踩坑提示**：如果宿主机存在环境变量 `SERVER__PORT`，Spring 的宽松绑定会覆盖配置文件里的端口，启动时务必显式传 `--server.port=8080`。项目里已改用自定义变量 `KB_GATEWAY_PORT` 规避。

### 方式三：单端口在线演示版（`deploy/online-demo/`）

给只能暴露一个 HTTP 端口的发布沙箱（App Publishing 等）准备的打包形态：把「网关契约 + Python 智能服务」折成一个 FastAPI 进程，不含 Java 与 Redis/MySQL/Milvus。

```bash
cd deploy/online-demo
python -m pip install -r requirements.txt
PORT=8090 python server.py       # 打开 http://127.0.0.1:8090/
```

- 后端逻辑直接复用 `agent/app`（拷贝），控制台复用网关静态页，`server.py` 只补 Token、缓存、健康结构等薄契约
- 固定 `RAG_MODE=memory`，启动时自动灌入示例制度汇编（203 个片段）；重启后由 SQLite 原文复建向量索引，示例内容变化会按摘要重建切片
- 定位是演示：无限流、无熔断，Token 与问答缓存都在进程内

### 冒烟验证

```bash
# 健康检查：kbAgent.reachable 应为 true
curl -s http://127.0.0.1:8080/actuator/health

# 取 Token
curl -s -X POST http://127.0.0.1:8080/api/v1/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"appId":"demo-app","secret":"demo-secret-change-me"}'
```

拿到 `accessToken` 后跳到[使用示例](#使用示例)。

### 浏览器打开演示控制台

两个服务起来后，访问 **http://127.0.0.1:8080/** 即可。网关内置了一个多视图控制台（`gateway/src/main/resources/static/`，原生 JS，无外部依赖、可离线使用），共 7 个视图：

| 视图 | 能做什么 |
|---|---|
| 数据总览 | 服务状态、内存与并发占用、解析能力、最近问答与快速入口 |
| 智能问答 | 流式问答、检索设置、查看原文、文档上传、搜索和复用历史问题 |
| 知识库 | 文本或文件（txt/md/pdf/docx）入库、解析信息回显、已入库文档清单 |
| 检索调试 | 调 topK 看召回与重排得分、片段定位信息与全文展开 |
| Agent 路由 | 意图置信度、路由决策、工具名、重试/重路由次数、结果 JSON |
| MCP 工具 | 已声明工具的参数结构，支持一键热加载 |
| 系统状态 | 完整健康详情（内存、并发闸、解析器、其他组件）与原始 JSON |

默认打开「智能问答」。点击输入框中的回形针可把文件加入共享知识库，按 Enter 发送问题，Shift + Enter 换行。「历史记录」保留本机最近 50 条提问及耗时等信息，不保存回答正文。

控制台使用演示凭据获取 Token。可在侧栏底部的账户设置中更改凭据或刷新 Token。凭据保存在当前浏览器的 localStorage 中。memory 模式使用模板组织检索片段，便于核对检索结果和引用来源。

前端源码位于 [gateway/src/main/resources/static](gateway/src/main/resources/static/)。`index.html` 提供页面结构和问答模板，`assets/app.js` 管理导航与设置，`core.js` 封装接口和公共组件，`chat.js` 与 `console.js` 分别负责问答和其他视图。修改后按[演示版说明](deploy/online-demo/README.md)同步静态文件，通过 HTTP 服务预览。

面试或汇报用的演示脚本（环境准备、逐步操作、可能的提问与应对）见 [docs/DEMO_PLAYBOOK.md](docs/DEMO_PLAYBOOK.md)。

仓库自带一份完整的示例知识库文档 [docs/samples/enterprise-handbook.md](docs/samples/enterprise-handbook.md)（星云科技企业管理规章制度汇编，17 章 155 条、约 1.28 万字，覆盖入职、考勤、休假、薪酬、绩效、差旅、报销、采购、信息安全、保密等）。在控制台「知识库」页的「文件上传」里选它即可入库，203 个片段，之后可以直接问「年假有几天」「病假工资怎么算」「采购 6 万元需要谁审批」。

### 配置项

全部变量见 [.env.example](.env.example)，最常改的几个：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RAG_MODE` | `memory` | `memory` 零依赖降级 / `real` 真实组件 |
| `KB_GATEWAY_PORT` | `8080` | 网关端口，避开 `SERVER__PORT` 覆盖问题 |
| `INTERNAL_TOKEN` | `change-me-internal-token` | 网关到 Python 的内网令牌，两端必须一致 |
| `AUTH_SECRET` | `change-me-auth-secret` | Token 签名密钥，**生产必须替换** |
| `APP_ID` / `APP_SECRET` | `demo-app` / `demo-secret-change-me` | 调用方凭据，**生产必须替换** |
| `GATEWAY_CACHE_MODE` | `memory` | `memory` 本地缓存 / `redis` 分布式缓存 |
| `RATE_LIMIT_CAPACITY` | `60` | 令牌桶容量 |
| `RATE_LIMIT_REFILL` | `1` | 每秒补充令牌数 |
| `AGENT_CONNECT_TIMEOUT_MS` | `500` | 连 Python 超时 |
| `AGENT_RESPONSE_TIMEOUT_MS` | `3000` | 等 Python 响应超时 |

## 使用示例

### 1. 取 Token

```bash
curl -s -X POST http://127.0.0.1:8080/api/v1/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"appId":"demo-app","secret":"demo-secret-change-me"}'
```

```json
{"code":"OK","data":{"accessToken":"eyJhbGciOi...","expiresIn":3600},"message":"ok"}
```

### 2. 文档入库

JSON 方式（适合系统对接）：

```bash
curl -s -X POST http://127.0.0.1:8080/api/v1/docs/ingest \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"docId":"hr-policy","text":"员工年假制度\n\n第一条 入职满一年不满十年的员工，每年享受带薪年假五天。"}'
```

```json
{"code":"OK","data":{"docId":"hr-policy","chunkCount":4,"duplicate":false,
"parserInfo":{"format":"txt","engine":"plain","pagesProcessed":1,"batches":1,
"totalBatches":1,"failedBatches":0,"partial":false,"tableCount":0}}}
```

文件上传方式（支持 `txt` / `md` / `pdf` / `docx`，单文件上限 20MB）：

```bash
curl -s -X POST http://127.0.0.1:8080/api/v1/docs/ingest \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@./handbook.pdf" \
  -F "docId=handbook"
```

同一 `docId` 重复提交相同内容时返回 `duplicate=true`，不会产生重复向量。memory 模式下若服务重启过（进程内向量已丢失），重复提交同一文档会幂等补写向量，无需换 `docId`。

查看已入库文档：

```bash
curl -s http://127.0.0.1:8080/api/v1/docs -H "Authorization: Bearer $TOKEN"
# → {"code":"OK","data":{"docs":[{"docId":"hr-policy","title":"","source":"","chunkCount":4,"createdAt":"..."}],"count":1}}
```

### 3. 流式问答（SSE）

```bash
curl -N -X POST http://127.0.0.1:8080/api/v1/chat/stream \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question":"年假有几天？","sessionId":"sess_a1b2c3d4e5f60718","topK":3}'
```

事件顺序：`citation*` → `token*` → `done`，异常时为 `error`。

| 事件 | 载荷 |
|---|---|
| `citation` | `citationId`、`text`、`source`、`locator` |
| `token` | `delta` 增量文本 |
| `done` | `answer`、`citationIds`、`route`、`degraded`、`cacheHit`、`truncated`、`clamped`、`agentCallId` |
| `error` | `code`、`message` |

`sessionId` 需形如 `sess_` + 16 位十六进制，格式不符返回 `INVALID_PARAM`。

### 4. 纯检索（不走生成）

```bash
curl -s -X POST http://127.0.0.1:8080/api/v1/retrieve \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"query":"报销 发票","topK":2}'
```

```json
{"code":"OK","data":{"chunks":[{"chunkId":"demo-policy#c0003","docId":"demo-policy",
"text":"差旅费报销需在出差结束后十个工作日内提交...","score":0.6679,
"locator":{"page":1,"offset":132,"paragraph":3,"start":0,"end":52}}],"count":2,"clamped":false}}
```

### 5. 引用跳原文

`citationId` 里的 `#` 需要 URL 编码为 `%23`：

```bash
curl -s "http://127.0.0.1:8080/api/v1/docs/demo-policy/chunks/demo-policy%23c0001" \
  -H "Authorization: Bearer $TOKEN"
```

### 6. Agent 调用（含工具路由）

```bash
curl -s -X POST http://127.0.0.1:8080/api/v1/agent/invoke \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question":"帮我创建一个工单，打印机坏了","sessionId":"sess_a1b2c3d4e5f60718"}'
```

```json
{"code":"OK","data":{"route":"ticket_create",
"answer":"工单已创建：{\"ticketId\":\"ticket_b6679c6f0d\",\"status\":\"CREATED\",\"duplicate\":false}",
"result":{"ticketId":"ticket_b6679c6f0d","status":"CREATED"},
"degraded":false,"retryCount":0,"toolName":"ticket_create",
"intentConfidence":0.6747,"routingDecision":"tool","rerouteCount":0,"totalAttempts":1}}
```

### 7. 查看与热加载 MCP 工具

```bash
# 经网关（需 Bearer Token，控制台「MCP 工具」页用的就是这两个）
curl -s http://127.0.0.1:8080/api/v1/tools -H "Authorization: Bearer $TOKEN"
curl -s -X POST http://127.0.0.1:8080/api/v1/tools/reload -H "Authorization: Bearer $TOKEN"

# 直连 Python 内部接口（需内网 Token，不外露）
curl -s http://127.0.0.1:8001/internal/tools/list \
  -H "X-Internal-Token: change-me-internal-token"

curl -s -X POST http://127.0.0.1:8001/internal/tools/reload \
  -H "X-Internal-Token: change-me-internal-token"
```

新增工具只需在 `agent/app/mcp/tools/` 放一个 YAML：

```yaml
name: jira_create_issue
description: 在 Jira 创建缺陷单
inputSchema:
  type: object
  properties:
    summary: {type: string, description: 缺陷标题}
    priority: {type: string, enum: [P0, P1, P2], default: P2}
  required: [summary]
exec:
  type: http
  method: POST
  url: "https://jira.internal/rest/api/2/issue"
  bodyTemplate: '{"fields":{"summary":"${summary}","priority":{"name":"${priority}"}}}'
  timeoutMs: 3000
retry:
  maxAttempts: 2
  backoffMs: 200
```

`${VAR}` 会先查工具入参、再查环境变量，所以凭据放在 `.env` 里即可，不必写进 YAML。HTTP 类工具受 `MCP_HTTP_ALLOWLIST` 主机白名单约束，默认只放行 `127.0.0.1` 与 `localhost`，上线前记得把目标域名加进去。

改完调一次 `reload`，无需重启服务。

### 8. 错误码

| 错误码 | HTTP | 含义 |
|---|---|---|
| `INVALID_PARAM` | 400 | 参数校验失败 |
| `UNSUPPORTED_FORMAT` | 400 | 文件格式不支持 |
| `UNAUTHORIZED` | 401 | Token 缺失或无效 |
| `FORBIDDEN` | 403 | 内网令牌错误 |
| `NOT_FOUND` | 404 | 文档或片段不存在 |
| `PAYLOAD_TOO_LARGE` | 413 | 上传超过 20MB |
| `RATE_LIMITED` | 429 | 触发限流 |
| `INTERNAL` | 500 | 未预期异常 |
| `DEP_UNAVAILABLE` | 503 | 下游不可用 |
| `TIMEOUT` | 504 | 下游超时 |

## 评测结果

215 条人工标注问题（普通问答 130 / 表格问答 45 / 跨文档 40），语料在 `eval/corpus/`。复现方式：

```bash
python eval/make_corpus.py
python eval/make_dataset.py
python eval/validate_dataset.py     # 加 --require-remote 走严格模式
python eval/run_eval.py             # → eval/reports/report.{json,md}
python eval/run_token_compare.py    # → eval/reports/token_compare.{json,md}
```

| 指标 | 实测 | 口径说明 |
|---|---|---|
| Top-3 召回命中率（文档级） | **98.14%** (211/215) | 前 3 个结果里出现正确文档 |
| Top-3 召回命中率（片段级） | **89.77%** (193/215) | 前 3 个结果里出现正确片段，口径更严 |
| 引用准确率 | **94.88%** (204/215) | `done.citationIds` 包含正确引用 |
| 引用精确率（micro） | **32.40%** (209/645) | 每答平均取 3 个引用，理论上限 33.33% |
| 跨文档命中率 | **82.50%** (33/40) | 答案需跨两份文档拼接，**未达 92%** |
| Token 平均降幅 | **39.61%**（中位数 44.29%） | 对比"整篇塞入上下文"基线，**未达 76%** |

三点必须说清楚：

**这些数字来自样例语料，不代表生产质量。** 语料是脚本生成的 4 份小文档，标注基于真实 chunk 构造。它能证明链路跑通、统计口径正确，不能外推成线上效果。

**跨文档 82.5% 没达标，原因是清楚的。** memory 模式的哈希向量是字符 n-gram，没有跨语义泛化能力；同时 Top-K 固定槽位容易被同文档的高频片段占满，跨文档场景天然吃亏。换上真实 Embedding 后需重测，这里不做乐观预估。

**Token 降幅仍有负样本。** 表格类平均 `+3.30%`，但 50 条样本中仍有 6 条负降幅，最差 `-33.25%`。原因在于 `table.pdf` 全文仅 532 字符，整篇塞入的基线 token 本就很低，而 RAG 侧还要计入引用段落与模板答案。负样本原样保留，没有剔除。

## 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 网关 | Java 17 · Spring Boot 3.4.5 · WebFlux | 非阻塞 SSE 中继，`FilePart` 处理上传 |
| 容错 | Resilience4j | 熔断 + 超时 + 降级 |
| 服务 | Python 3.11+ · FastAPI · Uvicorn | 内部 API，`X-Internal-Token` 隔离 |
| Agent | LangGraph | 状态图编排，Function Calling 声明工具 |
| 向量库 | Milvus | real 模式；memory 模式为内存向量表 |
| 缓存 | Redis / Caffeine 式内存缓存 | 问答结果缓存，键做 NFKC 归一化 |
| 存储 | MySQL / SQLite | 文档元数据与工单 |
| 解析 | pdfplumber · pypdf · python-docx | 双引擎优先回退 |
| 部署 | Docker Compose | 默认两服务，real 组件走 profile |
| 测试 | unittest（71 例） | 含降级、限流、SSE、评测流水线 |

## 项目结构

```text
.
├── docker-compose.yml             # 编排；real 组件走 profile
├── .env.example                   # 全部环境变量样例
├── CONTRIBUTING.md SECURITY.md    # 贡献指南 / 安全策略
├── .github/
│   ├── workflows/ci.yml           # CI：语法、导入、Java 打包、文档校验
│   ├── ISSUE_TEMPLATE/            # Bug 与特性模板
│   └── pull_request_template.md
├── gateway/                       # Java 网关（23 个源文件）
│   ├── pom.xml
│   └── src/main/
│       ├── java/com/enterprise/kb/gateway/
│       │   ├── auth/              # 鉴权：Filter / Service / Controller
│       │   ├── ratelimit/         # 令牌桶限流
│       │   ├── cache/             # QaCache 接口 + 内存/Redis 实现
│       │   ├── client/            # Python 客户端（WebClient）
│       │   ├── degradation/       # Python 不可用时的本地兜底
│       │   ├── service/           # SSE 事件编排
│       │   ├── controller/        # 对外接口
│       │   ├── common/ dto/ config/  # 统一响应、DTO、配置绑定
│       │   └── GatewayApplication.java
│       └── resources/
│           ├── application.yml
│           └── static/            # 多视图演示控制台（原生 JS）
│               ├── index.html
│               └── assets/app.css · app.js
├── agent/                         # Python 服务
│   ├── requirements.txt
│   └── app/
│       ├── core/                  # 端口抽象 / 模型 / 工厂 / 并发闸 / 监控
│       ├── adapters/              # 7 个端口的真实与降级实现
│       ├── parsing/               # 解析 / 分块 / PDF 引擎 / OCR / 分批
│       ├── rag/                   # 召回 + 重排 + 组装
│       ├── agent/                 # 图编排 + 意图打分
│       ├── mcp/                   # 工具注册表 + 执行器 + YAML 声明
│       ├── api.py main.py         # 内部接口 / 应用入口
│       └── security.py schemas.py
├── eval/                          # 评测流水线
│   ├── corpus/                    # 样例语料
│   ├── dataset.jsonl              # 215 条标注
│   ├── make_*.py run_*.py         # 生成与评测脚本
│   └── reports/                   # 评测产物
├── tests/                         # 71 个集成用例（unittest）
├── deploy/online-demo/            # 单端口在线演示版（FastAPI 单进程）
│   ├── server.py                  # 网关薄契约：Token / 缓存 / 健康结构
│   ├── app/ static/ sample/       # 复用 agent/app、控制台、示例知识库
│   └── requirements.txt
└── docs/                          # PRD / 设计 / 测试报告 / 图示
    └── samples/
        └── enterprise-handbook.md   # 示例知识库文档（17 章 155 条，可直接上传入库）
```

## 关键设计取舍

**为什么缓存不放 Python。** 放在 Python 侧，很难证明一次请求真的省掉了检索；放在网关，命中即短路，Python 检索调用数不增加，`cacheHit` 成为可断言的事实。

**为什么健康检查在 Python 挂掉时仍报 UP。** 网关自身的存活不依赖 Python。如果 Python 一挂就让 liveness 探针失败，K8s 会重启一个本来健康的网关。所以总体状态看自身，`details.kbAgent` 才反映下游。

**为什么 memory 模式用哈希向量而不是随机向量。** 随机向量每次结果不同，测试无法断言；哈希 n-gram 是确定性的，虽然召回质量差，但能让测试稳定复现，同时把"向量库"这个端口真实地跑起来。

**为什么保留规则版 Agent 而不强依赖 LangGraph。** 可选依赖缺失时，规则版保证功能不缺失（三类路由仍然可用），只是决策质量下降。这样 CI 和离线环境都不需要装 LLM SDK。

**为什么分块要带 `index_offset`。** 一个文档可能解析出多个段落块，每块独立切分时如果下标从 0 开始，`chunkId` 就会重复，引用跳转会指错。这个 bug 在早期版本真实存在过，已修复并加了回归用例。

**为什么降级或零引用的回答不进缓存。** 知识库还是空的时候问一次，如果缓存了「未命中相关段落」这种降级回答，之后补完文档再问同一句，读到的仍是缓存里的空答案。所以网关只在 `degraded=false` 且 `citationIds` 非空时才写缓存。

**为什么 memory 模式重复入库要补写向量。** memory 的向量存在进程内，SQLite 里的文档元数据却会持久化。服务重启后向量没了、元数据还在，重复判定会直接把请求判成 duplicate 而不写向量，文档就永远检索不到。因此 `RAG_MODE=memory` 下 duplicate 分支会幂等补写一次向量；real 模式 Milvus 持久化，不受影响。

## 常见问题

**Q：memory 模式的回答像是把段落拼起来，是不是没做好？**
是的，它就是模板拼接。这个模式的目标是让全链路可运行、可测试、可复现，不追求答案质量。接真实模型走 `RAG_MODE=real`，协议层完全不变。

**Q：没有 API Key 能跑吗？**
能。memory 模式不需要任何外部服务。`agent/requirements.txt` 里的可选依赖（`pymilvus`、`openai`、`langgraph` 等）装了才会启用对应真实适配器。

**Q：能接 OpenAI 之外的模型吗？**
可以。`LLM` 端口只要求 `chat(messages) -> str` 和流式两个方法，任何兼容 OpenAI 协议的服务（vLLM、Ollama、通义、DeepSeek）都能接，改 `OPENAI_BASE_URL` 即可。

**Q：为什么不合成一个服务？**
因为故障域不同。AI 链路的依赖多、抖动大，业务鉴权和缓存不该跟着一起抖。拆开之后，Python 可以独立扩容、独立重启、独立换实现，也不用为了一个 PDF 解析库把 JVM 内存拉高。

**Q：支持多大的文档？**
单文件 20MB 上限，PDF 按 50 页分批。目前入库是请求内同步分批完成，超大文档（数千页）会长时间占用连接，还没有任务队列和进度查询接口，这是已知限制。

**Q：可以直接上生产吗？**
不建议直接上。至少需要：替换 `AUTH_SECRET` 和 `APP_SECRET`、关闭 `faultInject` 测试开关、把内存限流换成分布式限流、为入库加任务队列、跑通 real 模式的真实组件并重测指标。

**Q：测试怎么跑？**
先按[快速开始](#快速开始)起两个服务，然后 `python -m unittest discover -s tests -p "test_*.py" -v`。71 个用例，包含降级、限流、SSE、引用跳转和评测流水线。

## 路线图

- [ ] 入库异步化：任务队列 + 进度查询接口
- [ ] 真实 Embedding 下的指标重测，替换掉哈希向量的基线数字
- [x] 演示控制台：流式问答、引用溯源和响应式布局（`/`）
- [ ] 多租户隔离：按 `appId` 切分知识库与配额
- [ ] 配置文件化路由规则，替代当前的关键词表

## 贡献指南

欢迎提 Issue 和 PR。完整流程、代码约定和评审关注点写在 [CONTRIBUTING.md](CONTRIBUTING.md)，这里只列最短路径：

```bash
git checkout -b feat/your-feature
# 改代码
python -m compileall agent eval tests                    # 语法校验
python -m unittest discover -s tests -p "test_*.py"      # 全量回归
git commit -m "feat: 一句话说清做了什么"
git push origin feat/your-feature
```

几点底线：

- 新增能力要带测试，降级路径也要覆盖
- 改了接口契约同步更新 `docs/PRD.md`
- 影响检索或生成质量的改动，请附 `eval/run_eval.py` 的前后对比
- 安全问题不要开公开 Issue，按 [SECURITY.md](SECURITY.md) 反馈

CI 会检查 Python 语法与导入、Java 打包、YAML 与 README 章节完整性，红了先修再 review。

## 参与讨论

- [Discussions](https://github.com/YANLEI0817/kb-agent/discussions) — 配置、部署、指标口径、方案选型等开放讨论
- [Issues](https://github.com/YANLEI0817/kb-agent/issues) — 缺陷与特性建议，有模板引导
- [路线图](#路线图) — 已在计划内的事项，避免重复提

## 许可证

[MIT](LICENSE)。可商用、可修改、可闭源分发，保留版权声明即可。

---

如果这个项目对你有帮助，点个 Star 是最直接的支持。有问题欢迎开 Issue，我会尽量回。
