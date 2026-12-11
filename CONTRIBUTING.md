# 贡献指南

感谢愿意花时间改进这个项目。不管是一个错别字、一段文档说明，还是一个完整的特性，都有价值。

下面这些约定不是门槛，目的是让 review 快一点、返工少一点。

## 提 Issue 之前

- 先搜一遍现有 Issue 和 [Discussions](https://github.com/YANLEI0817/kb-agent/discussions)，同类问题可能已经有结论
- 使用问题（怎么配、怎么部署、指标怎么算）更适合放 Discussions，Issue 留给缺陷和特性
- 安全漏洞不要开公开 Issue，按 [SECURITY.md](SECURITY.md) 的方式反馈

## 本地开发

前置：JDK 17+、Maven 3.9+、Python 3.11+。memory 模式不需要 Milvus、Redis、MySQL，也不需要 API Key。

```bash
git clone https://github.com/YANLEI0817/kb-agent.git
cd kb-agent

# Python 服务
cd agent
python -m pip install fastapi uvicorn pydantic httpx PyYAML python-multipart
RAG_MODE=memory INTERNAL_TOKEN=change-me-internal-token \
python -m uvicorn app.main:app --port 8001

# 网关（另开一个终端）
cd gateway
mvn -B -DskipTests package
RAG_MODE=memory \
INTERNAL_TOKEN=change-me-internal-token \
AUTH_SECRET=change-me-auth-secret \
APP_ID=demo-app APP_SECRET=demo-secret-change-me \
AGENT_BASE_URL=http://127.0.0.1:8001 \
java -jar target/kb-gateway.jar --server.port=8080
```

如果宿主机存在 `SERVER__PORT` 环境变量，Spring 的宽松绑定会覆盖端口，启动时记得显式传 `--server.port=8080`。

## 跑测试

测试是集成级别的，需要两个服务先起来。

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

当前 71 个用例，全部通过约需 46 秒。跑之前确认：

- `agent/data/` 下的 SQLite 没有被残留进程占用（服务活着时删库会导致误报）
- 8580 / 8001 / 8021–8027 端口没有残留监听
- 限流用例会把令牌桶打空，建议单独跑一遍再跑全量

评测流水线有独立的用例（`test_eval_pipeline.py`），依赖 `eval/` 下的语料与标注。

## 代码约定

**通用**

- 提交信息用 `feat:` / `fix:` / `docs:` / `test:` / `refactor:` / `chore:` 前缀，正文说清「为什么改」，而不只是「改了什么」
- 一个 PR 只做一件事。顺手重构请拆成独立提交
- 不要提交 `agent/data/*.sqlite3`、`tests/logs/`、`.env`、`target/`，`.gitignore` 已覆盖

**Python**

- 4 空格缩进，类型注解尽量写全
- 新增外部依赖前先想清楚：能不能做成可选依赖 + 缺失时降级？这是项目的基本设计
- 新增能力请同时覆盖正常路径和降级路径

**Java**

- 4 空格缩进，类名大驼峰，方法名小驼峰
- DTO 用 `record`，不用 Lombok（JDK 25 下 Lombok 1.18.36 会崩）
- 异常必须落到 `GlobalExceptionHandler` 的具体分支上，不要靠兜底 `Exception` 吞掉

**文档**

- 改了接口契约，同步更新 `docs/PRD.md` 的契约表
- 改了架构或数据流，同步更新 `docs/DESIGN.md` 与 README 的 mermaid 图
- 新增限制或未验证项，写进 README「已知限制」，不要用「已实现」掩盖「未验证」

## 提 PR

1. 从 `main` 切分支：`git checkout -b feat/your-feature`
2. 改完自查：

   ```bash
   python -m compileall agent eval tests
   python -m unittest discover -s tests -p "test_*.py"
   ```

3. 推送并开 PR，按模板填写「做了什么」「怎么验的」
4. CI 会检查语法、Java 打包、YAML 与 README 章节完整性，红了先修

review 时我通常关注三件事：边界情况有没有考虑到、降级路径是不是还通、文档和代码说的是不是一回事。

## 关于指标

如果改动影响检索或生成质量，请在 PR 里附上 `eval/run_eval.py` 的前后对比。指标有升有降都正常，怕的是只贴达标的、不提退化的。这个项目对数字的态度是：没达标的写清楚为什么，比凑一个好看的数字更有用。
