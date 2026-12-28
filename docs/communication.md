# 通信与数据队列

M1 提供真实的 TCP 服务端（不是模拟）、接收事件规则匹配、触发器驱动的流程运行，以及跨流程数据队列。

## 1. TCP 服务端

`uiagent/communication/tcp_server.py`，基于 `asyncio.start_server`。

- **协议**：行协议，每行以 `\n` 结尾（兼容 `\r\n`，解析时去掉行尾）。UTF-8 解码，非法字节用替换字符。
- **连接上限**：`UIAGENT_TCP_MAX_CONNECTIONS`（默认 16）。超出时立即关闭新连接并累加 `rejected`。
- **空闲超时**：`UIAGENT_TCP_IDLE_TIMEOUT_S`（默认 300 秒），超时断开连接。
- **行长上限**：`UIAGENT_TCP_MAX_LINE_BYTES`（默认 65536）。超限累加 `errors` 并断开连接。
- **广播**：`broadcast(payload)` 向当前所有连接写入，返回接收方数量；无连接时返回 0 并记入 `tx`。写入前检查 `writer.is_closing()`，对端已关闭的连接直接剔除；每条连接有**有界发送队列**，写满的慢消费者被丢弃并清理，绝不阻塞事件循环、也不影响其它连接的正常数据。
- **处理链异常**：行处理抛异常只累加 `errors` 并记日志，**不会**断开连接。
- **监听端口**：`UIAGENT_TCP_PORT`（容器内固定 5000；compose 用 `${UIAGENT_TCP_PUBLISH_HOST:-0.0.0.0}:${UIAGENT_TCP_HOST_PORT:-15088}:${UIAGENT_TCP_PORT:-5000}` 映射，默认宿主机 `0.0.0.0:15088`）。启动失败不影响 HTTP 服务，但会把原因写进 `bindError`（见下），`/health` 的 `status` 同时变为 `degraded`。
- **停止**：`stop()` 先取消排空任务再 `await asyncio.gather(..., return_exceptions=True)` 收尾，不会留下悬挂任务。

`GET /api/v1/communication/status` 返回 `tcp`：

| 字段 | 含义 |
| --- | --- |
| `running` / `host` / `port` | 是否在监听、绑定地址、实际监听端口（配置 0 时为内核分配端口） |
| `hostPort` | 宿主机映射端口（`UIAGENT_TCP_HOST_PORT`），前端与外部设备按此连接；与容器内 `port` 可能不同 |
| `connections` / `maxConnections` / `rejected` | 当前连接数、上限、被拒次数 |
| `errors` | 行处理或行长错误累计 |
| `bindError` | 端口绑定失败原因（成功为 `null`）；同一份值也出现在响应体顶层与 `/health` |
| `startedAt` | 启动时间戳 |
| `lastReceived` | 最近一次收到的整行文本 |
| `rx` / `tx` | 最近 200 条收发记录（含时间、来源 `socket` / `simulated`、对端、预览文本） |

## 2. 接收事件与触发器

配方里的 `communicationReceiveEvents` 声明如何把一行文本拆成字段：

- 全部字段 `length <= 0` 时按 `separator`（默认 `,`）拆分，按声明顺序依次对应；字段多于实际分段时补空串。
- 否则按每个字段的 `start` / `length` 截取（`length <= 0` 表示截到行尾）。

`communicationTriggers` 声明匹配后做什么：

- 只处理 `command == "run-flow"` 的触发器。
- 匹配规则：事件的所有 `rules` 都要满足（`equal` / `not-equal` / `contains` / `starts-with` / `ends-with`，比较前两端去空白）；引用了不存在的字段视为不匹配。
- 命中的触发器按 `priority` 升序执行；`targetId` 可以是流程 id 或流程名，缺省时触发全部“可外部触发的流程”（排除仅由数据队列异步触发的流程）。
- 每个目标以 `asyncio.create_task` 独立运行，`trigger` 为 `{"kind":"tcp","triggerId":…,"text":…}`；失败只记日志。
- 没有任何事件匹配时发布 `tcp.unmatched` 事件（WS 可见），行仍会记入 `rx`。

联调时可用 `POST /api/v1/communication/simulate-receive` 注入一行文本（来源标记为 `simulated`），无需真实设备。

内置示例的四个接收事件形如 `焊接面,trigger` / `皇冠面,trigger` / `外圆面,trigger`（`text-assembly`，分隔符 `,`），对应触发器 `targetId` 为流程名。

## 3. 发送

- 算子 `indusmind.send-data` 的 `output_type`：
  - `data-queue`：按映射组成一行（`key:value` 或单值）推入队列；
  - `communication-device`：`end_enable` + `end_info` 追加结尾符，`hex_send` 时按十六进制解析，失败则回退 UTF-8 文本并给 warning；随后 `tcp.broadcast`；
  - `global-variable`：写入全局变量（能转整数/浮点则转数值）。
- `POST /api/v1/communication/send {"text": "..."}` 直接向所有连接广播，返回 `{"sent":true,"recipients":N,"bytes":M}`。

## 4. 数据队列

`uiagent/communication/queues.py`，线程安全，按配方 `cacheRows` 做环形缓冲。

- `push(queue_ref, payload)`：`queue_ref` 可以是队列 id 或名称；队列满时丢弃最旧一行并累加 `dropped`；返回 `{queueId, queueName, depth, asyncTrigger, …}`。
- `take(queue_ref, rows, timeout_ms, run_id=, node_id=)`：取最近 `rows` 行；带 `run_id`/`node_id` 时**优先消费本轮预留的行**，预留耗尽才回落到实时队列；无数据时最多等待 `timeout_ms`（`UIAGENT_QUEUE_RECEIVE_TIMEOUT_MS`），返回 `(rows, ok)`。取走的行数永远等于 `taken` 的增量。
- `missing_for(requests)`：只读预检，返回行数不足的队列 id，不消耗任何行。
- `try_reserve(run_id, requests)`：在**同一把锁**里为一次运行原子预留 `(队列引用, 节点 id, 行数)`；全部够数才成功，否则一行都不消耗并返回缺失的队列 id。
- `release(run_id)`：把该运行预留但未被消费的行原样放回队列头部。
- `snapshot()`：`{id, name, depth, cacheRows, asyncTrigger, triggerFlowIds, columns, pushed, taken, dropped, reserved, lastRow}`。
- **异步触发**：`asyncTrigger=true` 且声明了 `triggerFlowIds` 时，入队回调把目标流程加入计划集合，去抖 `UIAGENT_QUEUE_TRIGGER_DEBOUNCE_MS`（默认 150ms）后按流程 id 排序依次运行，`trigger` 为 `{"kind":"queue"}`。去抖只合并极短间隔的重复信号：窗口结束后还要做**完整性检查**——目标流程里 `receive-data`（`source=data-queue`）引用的、且 `triggerFlowIds` 指向该流程的**全部**队列都必须有未消费数据，否则保留数据继续等待并发布 `queue.incomplete`，**单个工位入队绝不触发半套汇总**。
- **一轮一整套**：运行前用 `try_reserve` 原子预留，预留成功才启动；一轮跑完后若队列里还剩完整一套，立即再触发下一轮（单次排空上限 64 轮），不丢行、不重复消费。
- **数据不足显式失败**：手动运行汇总流程、或运行中出现 `empty` / `error` 节点时，整轮以 `status:"incomplete"` 结束（`incomplete.reason` 为 `queue_data_incomplete` 或 `run_failed`，`incomplete.missing` 列出缺失队列），全局变量 / TCP 广播 / 队列写入全部丢弃，不会写出半套统计或半条报文。

内置示例的三条队列 `dq-weld` / `dq-crown` / `dq-outer` 都声明了 `asyncTrigger` 并触发“三工位_结果汇总输出”流程。

## 5. 排错

| 现象 | 排查 |
| --- | --- |
| 设备连不上 | `GET /communication/status` 看 `running`、`bindError` 与 `port` / `hostPort`；容器端口与宿主机映射是否一致 |
| 收到行但流程不跑 | WS 是否出现 `tcp.unmatched`；检查接收事件的 `rules`（字段名、大小写与空白）与触发器 `command` 是否为 `run-flow` |
| 连接被断开 | `errors` 是否增长（行长超限）；`rejected` 是否增长（连接数超限）；空闲超时 |
| 队列触发不生效 | 队列 `asyncTrigger` 与 `triggerFlowIds`；去抖时间是否过大；流程是否被 `POST /schemes/restore` 清空 |
| 汇总流程一直是 `incomplete` | 三个工位队列是否都有未消费数据（`depth` / `reserved`）；`incomplete.missing` 列出的是缺哪几条队列 |
| 发送无接收方 | `recipients` 为 0 表示当前没有连接 |
