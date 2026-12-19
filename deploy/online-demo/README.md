# KB Agent 在线演示版（单端口打包）

把「Java 网关 + Python AI 服务」的双服务项目折成一个 FastAPI 单进程，用于只能暴露一个 HTTP 端口的发布沙箱（如 App Publishing）。

## 内容来源

| 目录 | 来源 | 说明 |
|---|---|---|
| `app/` | `agent/app` 拷贝 | 解析、分块、向量召回、重排、Agent 路由、MCP 工具的真实实现 |
| `static/` | `gateway/src/main/resources/static` 拷贝 | 7 视图演示控制台 |
| `server.py` | 新增 | 网关对外契约的极薄一层：Token、缓存、接口路径、健康结构 |

> `app/` 与 `static/` 是拷贝的，修改原始代码后需要重新同步（见下方命令），不要直接改这里的拷贝。

## 与完整双服务版的差异

- 固定 `RAG_MODE=memory`：向量与缓存都在进程内，**重启即清空**
- 没有 Java 网关的限流、熔断、Resilience4j 超时与本地兜底服务
- Token 存在进程内字典，不能多副本
- 默认演示凭据 `demo-app / demo-secret-change-me`，可用 `DEMO_APP_ID` / `DEMO_APP_SECRET` 覆盖

## 本地运行

```bash
cd deploy/online-demo
python -m pip install -r requirements.txt
PORT=8090 python server.py
# 打开 http://127.0.0.1:8090/
```

## 发布到在线沙箱

用发布工具把本目录作为 `directory` 提交，语言为 Python，监听 `PORT` 环境变量，绑定 `0.0.0.0`。

## 同步拷贝目录

```bash
cd <repo-root>
rm -rf deploy/online-demo/app deploy/online-demo/static
cp -r agent/app deploy/online-demo/app
cp -r gateway/src/main/resources/static deploy/online-demo/static
find deploy/online-demo -type d -name "__pycache__" -prune -exec rm -rf {} +
```

## 支持的接口

与网关契约一致：

- `POST /api/v1/auth/token`
- `POST /api/v1/chat/stream`（SSE：citation* → token* → done）
- `POST /api/v1/docs/ingest`（JSON / multipart）
- `GET /api/v1/docs`
- `POST /api/v1/retrieve`
- `GET /api/v1/docs/{docId}/chunks/{chunkId}`
- `POST /api/v1/agent/invoke`
- `GET /api/v1/tools`、`POST /api/v1/tools/reload`
- `GET /actuator/health`、`GET /health`
- 静态控制台 `GET /`
