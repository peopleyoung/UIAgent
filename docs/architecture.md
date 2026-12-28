# UIAgent M1 后端架构

本文描述 M1 后端（`backend/`）的分层、模块职责、运行模型与安全边界。内容与代码一一对应，改代码时请同步改文档。

## 1. 分层总览

| 层 | 包 | 职责 |
| --- | --- | --- |
| 接口层 | `uiagent/api/` | REST 路由、WebSocket、统一错误映射、请求体校验 |
| 编排层 | `uiagent/engine/` | 方案装载、运行调度、DAG 执行、节点结果采集、事件聚合、帧缓存 |
| 算子层 | `uiagent/operators/` | 算子注册表、端口/参数契约、参数合并与校验、安全表达式、14 个算子实现 |
| 配方层 | `uiagent/recipe/` | `.improject`（schemaVersion 6）解析、数据模型、Manifest 生成 |
| 通信层 | `uiagent/communication/` | 真实 asyncio TCP 服务端、接收事件规则、数据队列 |
| 输入源 | `uiagent/assets/` | 目录浏览与路径安全、上传净化与落盘、Windows 路径映射、合成样本 |
| 看板 | `uiagent/a2ui/` | 官方 A2UI Catalog、提示词、官方解析与校验、自定义严格校验、看板文档与协议消息 |
| 大模型 | `uiagent/llm/` | 网关（主机白名单、错误码、脱敏）与看板编排（双重校验 + 重试） |
| 持久化 | `uiagent/storage/` | SQLite：方案、参数/来源覆盖、看板草稿与版本、全局变量、运行记录、节点结果 |
| 配置 | `uiagent/config.py` | 全部环境变量集中读取，容器与本地测试可覆盖 |

## 2. 目录结构

```
backend/
  pyproject.toml            依赖与 ruff / mypy / pytest 配置
  requirements.txt          运行期依赖（与 pyproject 保持一致）
  Dockerfile                运行镜像 uiagent-v2-backend
  Dockerfile.test           测试镜像 uiagent-v2-test
  src/uiagent/
    app.py                  create_app 工厂：生命周期、路由、CORS
    config.py               Settings（全部来自 UIAGENT_* 环境变量）
    api/                    routes_system / routes_runtime / routes_assets /
                            routes_board / routes_ai / routes_comm / ws / errors / deps
    engine/                 runtime.py（Runtime） runner.py（FlowRunner）
                            dag.py（拓扑排序、端口回退） values.py（序列化）
                            frames.py（PNG 帧缓存）
    operators/              base.py（契约与注册表） params.py（参数合并/校验）
                            safe_expr.py（AST 白名单表达式）
                            vision.py / logic.py / comm.py（14 个算子）
    recipe/                 parser.py / models.py / manifest.py
    communication/          tcp_server.py / queues.py / rules.py
    assets/                 browse.py / uploads.py / path_mapping.py / synthetic.py
    a2ui/                   catalog.py + catalog/vision_catalog.json
                            protocol.py / validator.py / board.py
    llm/                    gateway.py / orchestrator.py
    storage/                db.py
  tests/                    conftest.py + 10 个测试模块（329 项）
docs/                       本目录
examples/                   内置 .improject 与合成样本图像
docker-compose.yml          编排（项目名 uiagent-v2）
```

## 3. 数据流

```
.improject ──parse_improject──▶ ParsedRecipe ──build_manifest──▶ Manifest（REST /manifest、LLM 上下文）
                                    │
                                    └─ Runtime._apply_scheme：写入 SQLite（方案、覆盖、全局变量、队列声明）

触发源 ──▶ Runtime.run_flow(flow_ref, trigger)
  · POST /runs（manual）
  · TCP 行到达 → 接收事件匹配 → 触发器（kind=tcp）
  · 队列入队且 asyncTrigger → 去抖后触发（kind=queue）
  · 连续运行（continuous）
        │
        ▼
FlowRunner.run：build_graph 拓扑序 → 逐节点
  输入装配（按连线取上游原始输出）→ 参数合并（配方值 + 在线覆盖）
  → asyncio.to_thread(算子 execute) → OperatorResult
  → 节点结果（inputs / outputs / intermediates / valueTypes / params / warnings / error）
        │
        ├─▶ Runtime.node_results + SQLite node_results
        ├─▶ 帧缓存（图像端口 → imageId，GET /frames/{id} 取 PNG）
        ├─▶ 事件 publish → 20ms 聚合批次 → WebSocket
        └─▶ 运行记录（summary、status）→ SQLite runs + /runs/recent
```

## 4. 运行模型

- **拓扑执行**：`engine/dag.py` 按连线构建依赖图并做拓扑排序；存在循环依赖的节点不执行，直接产出 `DAG_CYCLE` 错误结果（绝不静默跳过）。
- **端口类型回退**：目标端口类型与来源端口类型不一致时，先在来源算子的输出端口里找同类型端口回退（记 `PORT_TYPE_FALLBACK` 信息级诊断）；找不到同类型兄弟端口时仍按原端口取值并记 `PORT_TYPE_COERCION` 警告，由算子自行做安全转换。
- **节点状态**：`ok` / `ng`（`ok_ng is False`）/ `error` / `skipped`（被禁用或上游失败）/ `empty`（声明了输出端口但没有任何输出）。
- **运行状态**：`error` > `partial`（含 skipped/empty）> `ng` > `ok`。
- **并发**：每个流程一把 `asyncio.Lock`（同一流程不并发重入），全局 `asyncio.Semaphore(UIAGENT_MAX_WORKERS)` 限制同时运行的流程数。
- **线程模型**：算子 `execute` 通过 `asyncio.to_thread` 在工作线程执行，因此算子只能通过 `ctx.services` 访问运行期服务（队列、全局变量、TCP、游标、输入源），**不要**在算子里直接操作事件循环或全局状态。运行期服务全部加锁，事件发布使用 `loop.call_soon_threadsafe`。
- **在线改参**：`PUT /nodes/{id}/params` 写 `param_overrides` 并落库，下一次运行立即生效；`POST /schemes/restore` 还原为导入时的配方（清空覆盖、队列、全局变量、节点结果与统计）。
- **输入源**：配方里的 Windows 路径先查 `UIAGENT_PATH_MAP`，未命中退化为“末段目录名挂到第一个图片根目录”，并在 `source_info.origin` 标注 `recipe-path` / `mapped` / `basename-fallback` / `relative`；在线覆盖（`PUT /nodes/{id}/source`）必须落在允许根目录内。

## 5. 事件与 WebSocket

- 事件类型：`run.started`、`node.finished`、`run.finished`、`params.changed`、`source.changed`、`stats.reset`、`continuous.started`、`continuous.stopped`、`tcp.unmatched`。
- 聚合：事件先入 `_pending`，20ms 后合并为一个 `{"type":"batch","seq":N,"at":…,"events":[…]}` 下发，`seq` 单调递增。
- 瘦身：批次内 `node.finished` 的节点载荷会去掉 `params`；单条消息超过 `MAX_WS_MESSAGE_BYTES` 时降级为最小事件（type/runId/flowId/node 摘要）。
- 背压：每个订阅者队列上限 256，满了丢最旧的一条，保证新事件能进来。

## 6. 持久化

SQLite（默认 `/data/db/uiagent.db`），表：`schemes`、`param_overrides`、`source_overrides`、`boards`、`board_versions`、`globals`、`runs`、`node_results`。重启后 `Runtime.startup()` 自动恢复激活方案、参数/来源覆盖、全局变量、最近节点结果与运行历史；看板草稿与已发布版本独立保存（发布不清空草稿，版本按 `UIAGENT_BOARD_VERSION_KEEP` 保留）。

## 7. 安全边界

- **路径**：`resolve_within_roots` 先 `resolve()` 再校验是否落在允许根目录内，路径穿越与软链接逃逸一律 `PATH_FORBIDDEN`；浏览列表跳过软链接。
- **上传**：文件名去目录成分、净化字符、强制图片扩展名；逐个校验可解码、体积与数量上限。
- **表达式**：`operators/safe_expr.py` 只用 AST 白名单求值，禁用属性、下标、推导式、lambda、import、非白名单函数、关键字参数，限制长度、节点数与幂指数；模块内不调用 `eval`/`exec`/`compile`。
- **看板**：绑定路径必须以 `/live/` 开头；禁止 `@call`；`ActionButton` 事件名白名单 `flow.run` / `stats.reset` / `param.reset`；布局 12 列、不得重叠。
- **大模型**：网关主机白名单 fail-closed（未配置即全部拒绝），拒绝非 http(s)、带凭据的 URL；错误体与响应里的密钥一律脱敏；`.env` 密钥不出现在任何接口响应中。
- **导入**：方案文件上限 32 MB，示例导入只接受 `.improject` 且只取 basename。

## 8. 端口与网络

| 用途 | 容器内 | 宿主机（M1 自测） | 说明 |
| --- | --- | --- | --- |
| HTTP / WebSocket | 8000 | 18188 | 对外 5188 留给 M2 |
| TCP 服务端 | 5001 | 15088 | 行协议，`\n` 结尾（兼容 `\r\n`） |

Docker 网络 `uiagent-v2-net` 使用 `172.30.0.0/24`（避开宿主机已用的 172.17/20/21/24/29）。宿主机端口一律绑定回环地址。
