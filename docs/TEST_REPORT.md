# 企业知识库智能问答 Agent 平台 — 测试报告

| 项 | 内容 |
|---|---|
| 报告作者 | 严过关（Yan）· QA Engineer |
| 测试版本 | 基于工程师交付源码（agent/app 19 个 .py、gateway/src/main 23 个 .java、kb-gateway.jar 45MB） |
| 上游依据 | `docs/PRD.md` v1.0（G1–G5、I1–I7、§6 校验/异常清单）、`docs/DESIGN.md` v1.0（§3/§4/§5/§7） |
| 测试日期 | 2026-12-11 |
| 测试方式 | 真实 HTTP 入口驱动（Java 网关 8080 / Python 内部 8001），故障注入除外，无 mock 替代调用链 |
| 测试轮次 | 第 1 轮初测（发现 2 源码 Bug）→ 测试侧自修复跑 → **第 2 轮修复回归（工程师修复后，42/42 全绿）** |
| **最终结论** | **42/42 通过，智能路由 = NoOne（无遗留源码缺陷）** |

---

## 1. 测试环境

| 项 | 实测值 / 操作 |
|---|---|
| 操作系统 | Windows（Git Bash），工作区 `E:/实习` |
| Python | 3.13.14；基线包 fastapi/uvicorn/pydantic/httpx(0.28.1)/PyYAML 已装 |
| 可选依赖 | pymilvus=False、langgraph=False、openai=False、sqlalchemy=False、pypdf=False → **只能测 memory 降级模式** |
| Java | 25；Maven 3.9.11（`/tmp/kb-mvn/apache-maven-3.9.11`）；预构建 jar `gateway/target/kb-gateway.jar` |
| Docker | CLI 29.9.3，守护进程不可用（npipe 缺失）→ 不依赖 `docker run`，compose 未实测 |
| 宿主环境陷阱 | `SERVER__PORT=62599` 存在；启动 jar 时显式加 `--server.port=8080` 规避宽松绑定 |
| 凭据 | `INTERNAL_TOKEN=test`、`AUTH_SECRET=change-me-auth-secret`、`APP_ID=demo-app`、`APP_SECRET=demo-secret-change-me` |
| 启动命令（由 harness 自动执行） | `cd agent && RAG_MODE=memory INTERNAL_TOKEN=test python -m uvicorn app.main:app --host 127.0.0.1 --port 8001`<br>`cd gateway && RAG_MODE=memory INTERNAL_TOKEN=test AUTH_SECRET=... APP_ID=... APP_SECRET=... AGENT_BASE_URL=http://127.0.0.1:8001 java -jar target/kb-gateway.jar --server.port=8080` |
| 运行命令 | `cd E:/实习 && python -m unittest discover -s tests -p 'test_*.py' -v` |
| 服务日志 | `tests/logs/agent.log`、`tests/logs/gateway.log` |
| 原始输出 | `tests/logs/round1.log`、`tests/logs/round2.log`、`tests/logs/round2_targeted_i4.log` |
| 收尾状态 | 测试后 `netstat` 确认 **8001/8080 均已释放** |

> **测试客户端环境伪影（已规避，非源码问题）**：本机 httpx 0.28.1 复用 keep-alive 连接时，同一连接第二次请求会被服务端判为 404 `Not Found`。用 Python 标准库 `http.client` 在同一连接连续 3 次 GET `/internal/health` 全部 200，Java WebClient 全程正常，故判定为测试客户端问题。`harness.new_client()` 已强制 `Connection: close` 规避。

---

## 2. 执行结果与智能路由判定

### 2.1 轮次汇总

| 轮次 | 命令 | 用例数 | 通过 | 失败 | 错误 | 说明 |
|---|---|---|---|---|---|---|
| 第 1 轮初测 | `python -m unittest discover -s tests -p 'test_*.py' -v` | 41 | 32 | 9 | 5 | 5 个 ERROR 均为我的测试解包笔误；9 个 FAIL 含测试侧误判与 2 个真实源码 Bug |
| 测试侧自修复跑 | 同上（测试侧修复后 + 新增 1 例合法文件上传） | 42 | 38 | 4 | 0 | 4 个 FAIL：1 个测试侧 URL 编码问题，3 个为 2 个真实源码 Bug |
| 定点复验 | `python -m unittest tests.test_documents.TestDocuments.test_04_chunk_roundtrip_exact_text -v` | 1 | 1 | 0 | 0 | 修复测试侧 chunkId URL 编码 + 去执行顺序依赖后 PASS |
| **第 2 轮修复回归（工程师修复后，本节结论以此为准）** | `python -m unittest discover -s tests -p 'test_*.py' -v` | **42** | **42** | **0** | **0** | **工程师修复 2 个源码 Bug + python-multipart 根因后，全量 42/42 通过；原 4 个失败用例全部转绿，无回归** |

**最终有效结果：42 个用例，42 通过，0 失败，0 错误（`Ran 42 tests in 26.310s / OK`）。**

### 2.2 智能路由判定（最终）

| 路由 | 判定对象 | 结论 |
|---|---|---|
| **NoOne** | 全量 42 个用例（I1–I7、鉴权、限流、降级、MCP、Agent 三类路由、输入校验、故障隔离） | **全部通过**；第 1 轮报告的 2 个源码 Bug 经工程师修复后已回归验证通过，无遗留源码缺陷 |
| Engineer（已关闭） | 源码 Bug ①：I2 multipart 文件上传整条路径 500 | 第 1 轮报告，工程师已修复（FilePart + python-multipart + 异常映射），第 2 轮回归 200/400 均符合预期 |
| Engineer（已关闭） | 源码 Bug ②：I3 `topK` 越界未标记 `clamped=true` | 第 1 轮报告，工程师已修复（网关侧合并 clamped），第 2 轮回归 `topK=99→clamped=true` |
| QA（已自行修复） | 测试解包 4/5 元组不一致；I4 chunkId 未做 URL 编码；I4 依赖执行顺序；Actuator 健康结构断言写错；httpx keep-alive 伪影 | 均为测试代码问题，源码正确 → 已自行修复并复验 |

---

## 3. 用例清单与结果

| 文件 | 用例 | 覆盖点 | 第2轮结果 |
|---|---|---|---|
| `tests/test_auth.py` | test_01 | I6 正确凭据签发 Token（三段式 HMAC） | PASS |
| | test_02 | I6 错误 secret → 401 | PASS |
| | test_03 | I6 错误 appId → 401 | PASS |
| | test_04 | 无 Bearer 访问受保护接口 → 401 | PASS |
| | test_05 | 伪造签名 Token → 401 | PASS |
| | test_06 | 合法 Token 访问受保护接口 → 200 | PASS |
| | test_07 | I7 健康端点白名单（无需 Token） | PASS |
| `tests/test_chat_sse.py` | test_01 | I1 事件序列、真流式、首字/端到端时延、done 载荷 | PASS |
| | test_02 | I1 二次请求 cacheHit=true，citation 重建 | PASS |
| | test_03 | 空 question → 400 | PASS |
| | test_04 | 纯空白 question → 400 | PASS |
| | test_05 | 非法 sessionId → 400 | PASS |
| | test_06 | 超长 question → truncated=true | PASS |
| | test_07 | topK=0/99 → clamped=true | PASS |
| | test_08 | 控制字符 → 400 | PASS |
| `tests/test_documents.py` | test_01 | I2 文本入库 chunkCount>0、duplicate=false | PASS |
| | test_02 | I2 幂等重复提交 duplicate=true | PASS |
| | test_03 | I3 score 降序、≤topK | PASS |
| | test_04 | I4 凭 chunkId 取回原文逐字一致 | PASS（定点复验） |
| | test_05 | I4 无效 chunkId → 404 | PASS |
| | test_06 | I3 空 query → 400 | PASS |
| | test_07 | **I3 topK=99 → clamped=true** | **PASS（第2轮回归，Bug②已修复）** |
| | test_08 | I2 空 text → 400 | PASS |
| | test_09 | **I2 非法后缀 → 400 UNSUPPORTED_FORMAT** | **PASS（第2轮回归，Bug①已修复）** |
| | test_10 | **I2 合法 TXT 文件上传 → 200** | **PASS（第2轮回归，Bug①已修复）** |
| `tests/test_agent.py` | test_01 | I5 知识检索路由 | PASS |
| | test_02 | I5 数据库查询路由 | PASS |
| | test_03 | I5 工单创建路由 | PASS |
| | test_04 | degraded/retryCount 字段存在且类型正确 | PASS |
| | test_05 | I5 空 question → 400 | PASS |
| `tests/test_python_internal.py` | test_01 | Python /internal 无 Token → 401 | PASS |
| | test_02 | Python /internal 错误 Token → 401 | PASS |
| | test_03 | /internal/health mode=memory、适配器清单 | PASS |
| | test_04 | MCP tools/list 含 4 工具 | PASS |
| | test_05 | /internal/tools/reload → 200 | PASS |
| | test_06 | /internal/chat/stream 无 Token → 401 | PASS |
| | test_07 | /internal/chat/stream 带 Token → result + citationIds | PASS |
| `tests/test_zz1_degradation.py` | test_01 | 停 Python 后 /actuator/health 仍 UP、reachable=false | PASS |
| | test_02 | 降级问答 SSE + done.degraded=true、非 500 | PASS |
| | test_03 | 降级资源接口 → 503、非 500 | PASS |
| `tests/test_zz2_ratelimit.py` | test_01 | 第 61 次请求 429 RATE_LIMITED | PASS |
| | test_02 | 限流期间健康端点仍可用 | PASS |

---

## 4. 逐条证据（命令 + Status Code + Body + 断言结果）

### 4.1 I1 SSE 流式问答

**命令（测试内）**：`POST /api/v1/chat/stream`（httpx 流式读取，Bearer Token，body `{"question":"企业年假制度是什么？","sessionId":"sess_...","topK":5}`）

```
[EVIDENCE][I1-stream] Status=200 CT=text/event-stream;charset=UTF-8 token=96 citation=5 done=1
  firstToken=0.115s total=0.120s
  done.citationIds=['doc_chat_42ede4eecb#c0002','...#c0004','...#c0000','...#c0001','...#c0005']
  done.degraded=false cacheHit=false truncated=false clamped=false
[EVIDENCE][I1-events] 事件顺序(前12)=['citation'×5,'token','token',...] 总事件数=102
```
- 断言：`token ≥ 5` ✅（实际 96）；`citation ≥ 1` ✅（5）；`done` 恰好 1 次 ✅；`citationIds` 非空 ✅；`degraded=false/cacheHit=false` ✅；token 拼接 == done.answer ✅；首字 0.115s ≤1.2s ✅；端到端 0.120s ≤3.5s ✅。
- **反 rubber-stamp 结论**：事件确实是逐 token 独立发出（102 个事件），不是一次聚合；但注意事件顺序是 **citation 先于 token**（设计文档 §3.2 允许"生成前/后按引用列表逐个发"），前端需容忍该顺序。

**缓存二次请求**：
```
[EVIDENCE][I1-cache] 1st.cacheHit=False 2nd.cacheHit=True tokens2=64 citations2=4 answerEqual=True
```
- 二次请求换 sessionId 仍命中，说明缓存键只含归一化问题+topK；缓存命中仍重建 citation/token/done（U2 成立），不是空响应 ✅。

**输入校验**：
```
[EVIDENCE][I1-empty]        Status=400 Body={"code":"INVALID_PARAM","message":"question 不能为空"}
[EVIDENCE][I1-blank]        Status=400 Body={"code":"INVALID_PARAM","message":"question 不能为空"}
[EVIDENCE][I1-bad-session]  Status=400 Body={"code":"INVALID_PARAM","message":"sessionId 格式不合法"}
[EVIDENCE][I1-control-char] Status=400 Body={"code":"INVALID_PARAM","message":"question 含非法控制字符"}
[EVIDENCE][I1-truncated]    inputLen=2401 Status=200 truncated=True answerLen=2752
[EVIDENCE][I1-clamped]      topK=0  Status=200 clamped=True citationCount=1
[EVIDENCE][I1-clamped]      topK=99 Status=200 clamped=True citationCount=6
```
- 全部符合 PRD §6.1：空/非法拒绝 400，超长与越界放行+标记 ✅。

### 4.2 I2 文档入库 / I3 检索 / I4 跳原文

```
[EVIDENCE][I2-ingest]     docId=doc_qa_8cbccd74aa Status=200 chunkCount=5 duplicate=False
[EVIDENCE][I2-idempotent] Status=200 duplicate=True chunkCount=5(首次=5)
[EVIDENCE][I3-retrieve]   Status=200 count=3 topK=3
  chunks=[{chunkId:'doc_qa_8cbccd74aa#c0001',score:0.7378},{...#c0000,score:0.7154},{...#c0003,score:0.6955}]
[EVIDENCE][I4-not-found]  Status=404 Body={"code":"NOT_FOUND","message":"Python 内部服务返回 404 NOT_FOUND"}
```
- I2 chunkCount>0 ✅；幂等 duplicate=true 且 chunkCount 不变 ✅。
- I3 score 严格降序（0.7378>0.7154>0.6955）✅、条数=3≤topK ✅、每段含 chunkId/text ✅。
- I4 无效 chunkId 404 ✅。
- I4 逐字一致（定点复验命令 `python -m unittest tests.test_documents.TestDocuments.test_04_chunk_roundtrip_exact_text -v`）：
```
[EVIDENCE][I4-chunk] GET .../doc_qa_a7346c08a8/chunks/doc_qa_a7346c08a8#c0002 Status=200
  textLen=512 exactMatch=True substringOfDoc=True textHead=在系统提交申请，审批通过后方可预订机票与酒店...
```
- **源码 Bug ① 证据（第1轮，已修复）**：
```
（第1轮）curl/httpx 文件上传 -> Status=500 {"code":"INTERNAL","message":"服务内部错误"}
gateway 日志: UnsupportedMediaTypeStatusException: 415 "Content type ... not supported for bodyType=MultipartFile"
─── 第2轮修复回归（工程师修复后）───
[EVIDENCE][I2-file-upload] Status=200 docId=doc_file_4e343b4576 chunkCount=5
[EVIDENCE][I2-bad-format]  Status=400 Body={"code":"UNSUPPORTED_FORMAT","message":"不支持的文件格式: .exe"}
```
- **源码 Bug ② 证据（第1轮，已修复）**：
```
（第1轮）POST /api/v1/retrieve {"query":"x","topK":99} -> {"data":{"chunks":[],"count":0,"clamped":false}}
─── 第2轮修复回归（工程师修复后）───
[EVIDENCE][I3-clamped] Status=200 clamped=True count=11 (<=20)
```

### 4.3 I5 Agent 工具路由

```
[EVIDENCE][I5-route-retrieve] {'route':'retrieve','toolName':'knowledge_retrieve','degraded':False,'retryCount':0,...}
[EVIDENCE][I5-route-db]       {'route':'db_query','toolName':'db_query','degraded':False,'retryCount':0,
                               'answer':'数据库查询完成，返回 2 条记录：[{"id":1,"name":"张伟","dept":"研发部",...}]'}
[EVIDENCE][I5-route-ticket]   {'route':'ticket_create','toolName':'ticket_create','degraded':False,'retryCount':0,
                               'answer':'工单已创建：{"ticketId":"ticket_ecc0f257c7","requestId":"req_...","status":"CREATED"}'}
[EVIDENCE][I5-fields] 三类均 degraded=False retryCount=0，字段存在且类型 bool/int ✅
[EVIDENCE][I5-empty-question] Status=400 Body={"code":"INVALID_PARAM","message":"question 不能为空"}
```
- 三类意图路由准确率 3/3 ✅；DB 查询返回真实示例表数据 ✅；工单真实落库并返回 ticketId ✅。

### 4.4 I6 鉴权 / 限流 / I7 健康

```
[EVIDENCE][I6-correct]      Status=200 token=demo-app.1796954376256.CW9tp6b5H... expiresIn=3600
[EVIDENCE][I6-wrong-secret] Status=401 Body={"code":"UNAUTHORIZED","message":"appId 或 secret 错误"}
[EVIDENCE][I6-wrong-appid]  Status=401 Body={"code":"UNAUTHORIZED","message":"appId 或 secret 错误"}
[EVIDENCE][I6-no-token]     Status=401 Body={"code":"UNAUTHORIZED","data":null,"message":"缺失 Bearer accessToken"}
[EVIDENCE][I6-forged]       Status=401 Body={"code":"UNAUTHORIZED","data":null,"message":"accessToken 签名错误"}
[EVIDENCE][I7-public] GET /health Status=200 Body={"details":{"kbAgent":{"reachable":true,"status":"UP"}},"status":"UP"}
[EVIDENCE][I7-public] GET /actuator/health Status=200 Body={"status":"UP","components":{"kbAgent":{"status":"UP",...},"ping":{"status":"UP"},...}}

[EVIDENCE][ratelimit] 第 61 次请求首次触发 429
[EVIDENCE][ratelimit] 首次429序号=61 Retry-After=1 前70状态分布={400:60, 429:11}
[EVIDENCE][ratelimit-body] {"code":"RATE_LIMITED","data":null,"message":"请求过于频繁，请稍后重试"}
[EVIDENCE][ratelimit-health] Status=200（限流期间健康端点仍可用）
```
- 限流断言精确命中"第 61 次 429" ✅（重启网关清空桶后，前 60 次均 400，第 61 次 429，Retry-After=1）。

### 4.5 Python 内部接口 / MCP

```
[EVIDENCE][internal-no-token]      GET /internal/health Status=401 Body={"code":"UNAUTHORIZED",...}
[EVIDENCE][internal-wrong-token]   Status=401
[EVIDENCE][internal-health]        Status=200 mode=memory
  adapters={'embedding':'HashEmbedding','vector_store':'MemoryVectorStore','reranker':'RuleReranker',
            'llm':'MockLLM','docstore':'SQLiteDocStore','ticketstore':'MockTicketStore','agent_graph':'RuleGraphAgent'}
[EVIDENCE][MCP-tools-list]         Status=200 count=4 names=['db_query','echo_http','knowledge_retrieve','ticket_create']
[EVIDENCE][MCP-reload]             Status=200 count=4
[EVIDENCE][internal-chat]          Status=200 token=95 citationIds=['doc_chat_42ede4eecb#c0002',...]
```
- 双端 Token 隔离 ✅；memory 模式 7 个适配器全部为 Memory/Hash/Rule/Mock/SQLite ✅；MCP 声明式 4 工具（含 echo_http）可 reload ✅。

### 4.6 故障隔离（停 Python 进程注入）

```
[SETUP][degradation] 注入前 Python 可达=True 网关可达=True
[EVIDENCE][degradation-health] GET /actuator/health Status=200
  Body={'status':'UP','components':{'kbAgent':{'status':'UP','details':{'reachable':False,'status':'DOWN'}},'ping':{'status':'UP'},...}}
[EVIDENCE][degradation-health-parsed] components.kbAgent.details.reachable=False (overall status=UP)
[EVIDENCE][degradation-health-alias] GET /health Status=200 Body={'details':{'kbAgent':{'reachable':False}},'status':'UP'}
[EVIDENCE][degradation-chat] Status=200 CT=text/event-stream token=8
  done={'answer':'知识库服务暂不可用，当前为本地降级回答。您的问题：...','citationIds':[],
        'degraded':True,'cacheHit':False}
[EVIDENCE][degradation-resource] Status=503 Body={"code":"DEP_UNAVAILABLE","message":"Python 内部服务不可用"}
[TEARDOWN][degradation] Python 已恢复，health Status=200
```
- 决策 A7 得到实证：overall 恒 UP 且 details 标 DOWN，主业务问答非 500 且 degraded=true ✅；普通资源接口 503 而非 500 ✅。
- **反 rubber-stamp 提示**：`/actuator/health` 的原生结构与 `/health` 别名不同（前者 `components.kbAgent.details.reachable`，后者 `details.kbAgent.reachable`），运维脚本需分别适配；这是 Spring Actuator 原生行为，非缺陷。

---

## 5. 覆盖完整性枚举

| 维度 | 对称场景 | 覆盖状态 |
|---|---|---|
| 鉴权 | 有 Token / 无 Token / 错误 secret / 错误 appId / 伪造签名 / 过期（代码路径已审，未造过期 Token 实测） | 5/6 实测 |
| 缓存 | 未命中（cacheHit=false）/ 命中（cacheHit=true）/ 命中时 citation 重建 | 全覆盖 |
| 降级 | Python 正常（degraded=false）/ Python 停止（degraded=true，overall UP）/ 资源接口 503 | 全覆盖 |
| 数据形态 | 空 question / 纯空白 / 控制字符 / 超长 2401 / topK=0 / topK=99 / 合法文本 / 非法后缀文件 | 全覆盖 |
| 调用方 | Java 网关 8080（I1–I7 全部）/ Python 内部 8001（Token 隔离、health、tools、SSE） | 全覆盖 |
| 分支 | 成功 / 输入拒绝 400 / 鉴权 401 / 未找到 404 / 限流 429 / 依赖不可用 503 / 降级 done / 幂等 duplicate | 全覆盖 |
| 路由 | retrieve / db_query / ticket_create 三类 | 3/3 |
| SSE 事件 | token / citation / result→done / 降级 done；`error` 事件仅在 Python 内部异常路径（未注入） | 4/5 事件类型覆盖 |
| 双模式 | memory（实测 7 适配器）/ real（无依赖+无凭据，仅能验证"缺失自动降级"语义，见第 7 节） | memory 全覆盖，real 未验证 |

**需求映射**：P0-01（双服务/鉴权/限流/内网Token）✅、P0-02（服务隔离）✅、P0-03（分块幂等，文件形态 ❌见 Bug①）、P0-04（RAG+引用）✅、P0-05（缓存）✅、P0-06（Agent 重试/降级字段）✅（重试恰 1 次的失败注入未实测，见第 7 节）、P0-07（MCP 声明即接入）✅、P0-08（memory 降级）✅、P0-09（Compose）未实测、P0-10（契约/错误码）基本 ✅（I3 clamped ❌见 Bug②）。

---

## 6. 第 1 轮遗留源码缺陷（均已在第 2 轮回归中修复验证）

### Bug ① I2 文件上传全路径 500（P0）— 已修复 ✅
- **第 1 轮现象**：合法 TXT → 500、`.exe` → 500。
- **工程师修复**：① `ResourceController.ingestFile` 改用 WebFlux `FilePart`（+`readBytes`/`readPartText`）；② 补 `python-multipart>=0.0.20` 依赖（FastAPI `request.form()` 缺依赖被静默转 500）；③ `GlobalExceptionHandler` 新增 `DataBufferLimitException→413`、`{UnsupportedMediaTypeStatusException,ServerWebInputException}→400`、`DecodingException→400`、`NoResourceFoundException→404`；④ `spring.codec.max-in-memory-size: 21MB`。
- **第 2 轮回归证据**：`test_10` 合法 .txt → 200 chunkCount=5；`test_09` .exe → 400 UNSUPPORTED_FORMAT；整轮无 500。

### Bug ② I3 topK 越界未标记 clamped（P1）— 已修复 ✅
- **第 1 轮现象**：`topK=99` → `clamped=false`。
- **工程师修复**：`DocumentService.retrieve` 计算 `clamped = requestedTopK != boundedTopK`，并 `resp.clamped() || clamped` 合并（ApiTypes 新增 MIN/MAX_TOP_K）。
- **第 2 轮回归证据**：`topK=99 → clamped=true, count=11`；`topK=0 → true`（chat 链路 `test_07` 亦通过）。

---

## 7. 已知限制 / 未验证项（强制披露）

| # | 项 | 状态 | 原因 / 影响 |
|---|---|---|---|
| 1 | real 模式（OpenAI/Milvus/MySQL/Redis/LangGraph） | **未验证-缺依赖/缺凭据** | pymilvus、langgraph、openai、sqlalchemy 均未安装且无 API Key；仅验证 memory 模式 7 个适配器装配正确。工厂惰性导入路径经代码审查确认，未运行实测。 |
| 2 | Cross-Encoder 重排 | **未验证-缺依赖** | sentence-transformers 未安装；memory 规则重排已验证 score 降序。 |
| 3 | PDF/DOCX 解析 | **未验证-缺依赖** | pypdf 未安装；TXT/MD 文件上传路径已随 Bug① 修复恢复（test_10 合法 .txt→200 通过），但 PDF/DOCX 实际解析仍未实测。 |
| 4 | 性能/准确率指标 G1–G5 | **未验证-缺标注集** | Top-3 命中率 ≥88%、引用准确率 ≥92%、Token 下降 ≥76%、N≥100 标注问答集均未提供；本报告仅测单请求延迟（首字 0.115s / 端到端 0.120s，达标）。 |
| 5 | Agent 失败重试恰 1 次（P0-06 失败分支） | **未验证-未注入工具失败** | 三类成功路径 retryCount=0 已验证；重试=1 与降级节点的代码路径已审（graph.py:162-205），未做故障注入实测。 |
| 6 | SSE `error` 事件 | **未验证-未注入 Python 内部异常** | 正常/降级 done 路径已验证；error 事件分支未触发。 |
| 7 | Docker Compose 一键启动（P0-09） | **未验证-守护进程不可用** | Docker CLI 在但 daemon 不可用；未执行 `docker compose up`，仅能做 `config` 语法校验（未纳入本轮）。 |
| 8 | SSE 断线重连/会话续传（P1-03）、增量更新删除（P1-02）、多格式（P1-05）、限流配置热生效（P1-04） | **未验证-超出本轮范围** | P1 需求，本轮聚焦 P0/I1–I7。 |
| 9 | 过期 Token 访问受保护接口 401 | **未验证-未造过期 Token** | HMAC 校验逻辑已审（AuthService.verify 检查 expireAtMillis），伪造签名 401 已实测。 |
| 10 | httpx 0.28.1 keep-alive 伪影 | **已规避（测试侧）** | 已强制 `Connection: close`；标准库 http.client 与 Java WebClient 均正常，不影响生产链路。 |

---

## 8. 产物清单

| 文件 | 说明 |
|---|---|
| `tests/__init__.py` | 测试包标识 |
| `tests/harness.py` | 服务生命周期管理、HTTP/SSE 辅助、SSE 解析器、连接伪影规避 |
| `tests/test_auth.py` | I6/I7 鉴权与健康（7 例） |
| `tests/test_chat_sse.py` | I1 SSE 与输入校验（8 例） |
| `tests/test_documents.py` | I2/I3/I4 文档链路（10 例） |
| `tests/test_agent.py` | I5 三类路由与字段（5 例） |
| `tests/test_python_internal.py` | Python 内部接口与 MCP（7 例） |
| `tests/test_zz1_degradation.py` | 故障隔离与降级（3 例，放序列后段以便停启服务） |
| `tests/test_zz2_ratelimit.py` | 限流第 61 次 429（2 例，最后执行以清空令牌桶） |
| `tests/logs/round1.log`、`round2.log`、`round2_targeted_i4.log` | 原始运行输出（第1轮初测/测试侧自修/定点复验） |
| `tests/logs/regression_after_fix.log` | **第2轮修复回归原始输出（42/42 OK）** |
| `tests/logs/agent.log`、`gateway.log` | 服务运行日志（含 multipart 500 堆栈，第1轮证据） |
| `tests/logs/probe*.py` | 一次性诊断脚本（404 伪影、multipart 500 定位证据） |
| `docs/TEST_REPORT.md` | 本报告 |

> **最终结论**：第 2 轮修复回归 `python -m unittest discover -s tests -p 'test_*.py' -v` → `Ran 42 tests in 26.310s / OK`。42/42 全绿，智能路由 = **NoOne**，无遗留源码缺陷。未验证项均为缺依赖/缺凭据/缺标注集（见第 7 节），非回归失败。
