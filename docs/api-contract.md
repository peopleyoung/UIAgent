# REST / WebSocket 契约

基地址 `/api/v1`；M1 自测 `http://127.0.0.1:18188`，对外 5188 留给 M2。所有请求体为 JSON（上传除外），响应为 JSON（帧图像除外）。

## 1. 统一错误

所有异常都映射成 `{"code", "message", "details"}`：

| HTTP | code | 来源 |
| --- | --- | --- |
| 422 | `RECIPE_INVALID` | 配方解析失败，`details.diagnostics` 为诊断列表 |
| 422 | `A2UI_PARSE_EMPTY` / `A2UI_PARSE_FAILED` / `A2UI_NO_COMPONENTS` / `A2UI_VALIDATION_FAILED` / `BOARD_GENERATION_FAILED` | AI 编排：模型输出解析失败或连续校验不通过（`details.attempts` / `details.lastFailure`）；`PATCH /board/components/{component_id}` 合并后整份校验不通过（`details.errors` / `details.warnings`） |
| 404 | `BOARD_NOT_PUBLISHED` | `GET /board/messages?source=published` 且从未发布过 |
| 400 | 其它 `A2UI_*` / `BOARD_*` | 看板解析、校验、版本、导入导出 |
| 400 | `PARAM_INVALID` / `UNSUPPORTED_OPERATOR` / 其它算子错误码 | 参数校验与算子层 |
| 400 | `PATH_FORBIDDEN` | 路径穿越、软链接逃逸、根目录未配置 |
| 502 | `LLM_CALL_FAILED` / `LLM_*` | 网关白名单、超时、HTTP 错误、响应异常；`LlmError` 最多再重试一次，仍失败按 502 原样抛出，**不会**被包成 400 的 `A2uiError` |
| 404 | `NOT_FOUND` | `KeyError` / `FileNotFoundError`（节点、流程、帧、示例不存在） |
| 400 | `BAD_REQUEST` | 其它 `ValueError`（如上传被拒、方案文件过大、`POST /runs` 的 `mode` 拼错或缺参） |

请求体校验失败由 FastAPI 返回 422（`detail` 数组）。

### 同源防护（写操作与 WebSocket）

`POST` / `PUT` / `DELETE` / `PATCH` 与 WS 握手都先过 `api/origin.py`：

- 请求**没有** `Origin`（curl、Python socket、服务端调用）一律放行；
- 有 `Origin` 时，只有它的 `host:port` 与请求 `Host`（反代场景取 `X-Forwarded-Host` 的第一段）相等，或命中 `UIAGENT_ALLOWED_ORIGINS` 才放行；
- 其余一律拒绝：HTTP 返回 `403 {"code":"ORIGIN_FORBIDDEN"}`；WebSocket 在 `accept()` 之前 `close(4403)`，握手直接以 HTTP 403 结束（不会升级，客户端也收不到 4403 帧），不做降级。

nginx 必须透传 `Host $http_host`（否则同源判定会因端口丢失而拒绝）。

## 2. 系统与方案

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | `{status, version, schemeLoaded, schemeId, schemeName, tcp, bindError, frames, llm:{configured, model, allowedHosts}}`（不含密钥）。TCP 端口绑定失败时 `bindError` 给出可读原因且 `status` 为 `degraded` |
| GET | `/operators` | `{operators:[定义], count}`；每个定义含 `opId` / `contractVersion` / `displayName` / `description` / `paramsSchema` / `inputPorts` / `outputPorts` / `intermediatePorts`（端口元素为 `{id, label, valueType, description}`） |
| GET | `/examples` | `{root, examples:[{name, sizeBytes}]}`（仅 `*.improject`） |
| GET | `/schemes` | `{schemes:[…], activeId}` |
| GET | `/schemes/current` | `{schemeId, name, loaded, epoch, flows, nodes}` |
| POST | `/schemes/import` | multipart `file`；上限 32 MB；返回 `{schemeId, name, sourceName, flows, nodes, epoch, diagnostics}` |
| POST | `/schemes/import-json` | `{content, sourceName}`，同上 |
| POST | `/schemes/import-example` | `{name}`，只取 basename 且必须 `.improject` |
| GET | `/schemes/export?original=true` | 导出配方 JSON。默认导出**当前生效**的配方：在线改过的参数已写回 `parameters[k].value`（`type` 等元数据保持不变）；`original=true` 返回导入时的原始配方 |
| POST | `/schemes/restore` | 清空参数/来源覆盖、全局变量、队列、节点结果、统计与帧；返回 `{schemeId, restored:true, epoch}`。**不重新导入配方**：导入过含未支持算子的配方后要先 `POST /schemes/import-example` 换回示例，界面「恢复示例配方」就是先导入示例再调本接口 |
| GET | `/manifest` | 方案清单（见第 6 节） |

### 方案代次（epoch）

导入（`/schemes/import`、`/schemes/import-json`、`/schemes/import-example`）与 `/schemes/restore` 都会**清空帧缓存**，此前取到的 `/api/v1/frames/{imageId}` 一律 404。为了让前端能识别「切换前取到的数据」，服务端维护一个只增不减的代次：

- 每次切换/恢复后 `epoch` 加一，出现在 `/schemes/current`、三个导入接口与 `/schemes/restore` 的响应体里；
- `state().live.scheme.epoch` 与 `GET /board/messages` 的 `epoch` 给出当前代次；
- 同时广播 `{"type":"scheme.changed","schemeId","epoch"}`（见第 10 节），背压降级时 `epoch` 仍保留。

切换响应与随后的广播数据里**绝不出现失效帧 URL**：帧缓存清空后，仍引用旧帧的图像端口值一律按帧过期处理（`imageUrl:null`、`expired:true`），前端据此显示「图像帧已失效」而不是去请求必然 404 的地址。前端必须丢弃代次落后的 `/state`、`snapshot` 与 `/board/messages` 结果。

## 3. 运行

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/runs` | `{mode?, flowId?, flowIds?, nodeId?, trigger?}`。`mode` 显式取值：`node`（必须带 `nodeId`，返回单节点记录并附 `scope:"node"` / `fallback`）、`flow`（必须带 `flowId`）、`all` / `batch`（跑全部可外部触发流程，或 `flowIds` 指定的多个）。**拼错或不支持的 `mode`、以及 `mode` 与必需参数不匹配一律 `400 BAD_REQUEST`，绝不静默退化成"跑全部流程"**。缺省 `mode` 时保持既有行为：带 `flowId` 跑单流程，否则跑全部可外部触发的流程（排除仅由数据队列异步触发的汇总流程，避免重复与乱序），返回 `{batch:true, flowIds, runs:[…], status, summary, trigger}`。任一流程不存在则整批 `404 NOT_FOUND`，**不会**留下部分运行 |
| POST | `/runs/continuous` | `{flowIds?, intervalMs?}`；缺省为全部可外部触发的流程；`intervalMs` 小于 `UIAGENT_CONTINUOUS_MIN_INTERVAL_MS` 返回 `400 BAD_REQUEST`；返回 `{running, flows, intervalMs}`。`/runs/continuous/stop` 立即停止当前循环（不会等下一轮） |
| POST | `/runs/continuous/stop` | 返回 `{running:false, flows}` |
| POST | `/runs/stop` | `/runs/continuous/stop` 的等价别名，返回体相同 |
| GET | `/runs/recent?limit=1..500` | `{runs:[{runId, flowId, status, trigger, startedAt, finishedAt, summary}]}`（无方案时为空数组） |
| GET | `/runs/latest` | `{run: 最近一条运行记录}`；有方案时取持久化记录，否则回退到内存里的最后一次运行；都没有时 `run` 为 `null` |
| GET | `/state` | `{live:{scheme, nodes, queues, globals, stats, trends, trendPoints, communication, continuous}}`；`live.scheme.epoch` 是方案代次（见「方案代次」小节） |
| GET | `/stats` | `{flows:{flowId:{flowId, flowName, runs, count_ok, count_ng, count_error, count_partial, lastStatus, lastRunAt, lastDurationMs}}, runsTotal, frames, lastRun}` |
| POST | `/stats/reset` | 清零统计并发布 `stats.reset`；同时把配方声明的统计型全局变量按配方初值复位（`ProductTotal` / `ProductOK` / `ProductNG` → 0，`ProductRate` → 配方 `initialValue`，缺省 0），快照与 WS 的 `globals` 一并更新 |
| GET | `/nodes/{nodeId}/params` | `{nodeId, opId, displayName, recipeParams, overrides, schema}` |
| PUT | `/nodes/{nodeId}/params` | `{values:{…}, rerun?, scope?, rerunScope?}`；HTTP 顶层 `code` 恒为 `PARAM_INVALID`，逐键原因在 `details.errors[]`（未声明键 `PARAM_UNKNOWN`，越界/类型不符 `PARAM_INVALID`）；**先校验再落库**，校验失败既不保存也不运行。`scope` 取值 `none` / `node` / `flow` / `scheme`（缺省：有 `rerun:true` 为 `flow`，否则 `none`；`rerunScope` 作为 `scope` 的兼容别名），其它取值 `400 BAD_REQUEST`。`node` 重跑该节点并尽量复用上游缓存输出，返回 `{nodeId, overrides, scope, run, fallback, reusedUpstream, missingUpstream}`：`fallback:null` 表示上游全部命中缓存（`reusedUpstream` 非空），`fallback:"upstream-rerun"` 表示缓存缺失、已补跑上游（`missingUpstream` 列出补跑的节点）。`flow` 重跑所属流程返回 `{…, run}`；`scheme` 重跑全部可外部触发流程返回 `{…, runs, status, summary}` |
| POST | `/nodes/{nodeId}/params` | `PUT /nodes/{nodeId}/params` 的等价别名，请求体与返回体完全一致 |
| DELETE | `/nodes/{nodeId}/params?keys=a,b` | 清除指定键的覆盖，缺省清空全部；返回 `{nodeId, overrides}` |
| GET | `/nodes/{nodeId}/result` | 最近一次节点结果（第 5 节）；无结果 `404 NOT_FOUND`。端口值与 `/state` 走**同一套帧过期过滤**：帧已淘汰时不再返回旧的 `imageUrl` |
| GET | `/nodes/{nodeId}/latest` | `/nodes/{nodeId}/result` 的等价别名 |
| GET | `/frames/{imageId}` | PNG 二进制（`Cache-Control: no-store`）；已淘汰 `404` |

并发与线程：同一流程一把 `asyncio.Lock`（不并发重入），全局 `asyncio.Semaphore(UIAGENT_MAX_WORKERS)`；算子在工作线程执行。

### 队列触发与数据完整性

跨流程数据队列（`docs/communication.md` 第 4 节）触发汇总流程时的规则：

- **完整性栅栏**：只有当目标流程里 `receive-data`（`source=data-queue`）引用的、且在队列 `triggerFlowIds` 中指向该流程的**全部**队列都至少有 1 行未消费数据时才会启动；所需行在**同一把锁里原子预留**，`receive-data` 优先消费本轮预留的行。
- **去抖只合并极短间隔的重复信号**：`UIAGENT_QUEUE_TRIGGER_DEBOUNCE_MS`（默认 150ms）窗口结束后仍会重新检查完整性；不完整就保留数据继续等待并发布 `queue.incomplete`，**绝不**因为单个工位入队就跑半套汇总。
- **不丢行、不重复消费**：一轮跑完后若队列里还剩完整一套，立即再触发下一轮（单次排空上限 64 轮）；队列快照里的 `taken` 与实际消费行数一致。
- **数据不足显式失败**：手动运行汇总流程、或任何队列 `receive-data` 取不到数据时，流程以 `status:"incomplete"` 结束，附 `incomplete:{reason:"queue_data_incomplete", missing:[队列 id…]}`，`nodes:[]`，**不执行任何节点、不写全局变量、不发 TCP**。整轮运行的全局变量 / TCP 广播 / 队列写入都进事务暂存，只要出现 `empty` 或 `error` 节点就整体丢弃（`reason` 分别为 `queue_data_incomplete` / `run_failed`），预留但未消费的行原样放回队列——因此**永远不会**写出半套 `ProductTotal` / `ProductOK`，也不会发出半条汇总报文。

## 4. 输入源资产

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/assets/roots` | `{roots:[{path, exists, imageCount, subdirCount}]}` |
| GET | `/assets/browse?path=…` | `{path, directories:[{name, path, imageCount}], imageCount, allowedRoots}`；跳过软链接；`PATH_FORBIDDEN` 拒绝越界 |
| POST | `/assets/input-sets` | multipart `files`（多图）；文件名净化 + 强制图片扩展名，逐个校验可解码、体积与数量上限；返回 `{ok, id, path, saved:[{name, path, bytes}], rejected:[{name, reason}]}`；有任何被拒即 `400 BAD_REQUEST` |
| PUT | `/nodes/{nodeId}/source` | `{path}`，必须落在允许根目录内；返回 `{nodeId, sourcePath}` |
| DELETE | `/nodes/{nodeId}/source` | 清除覆盖；返回 `{nodeId, sourcePath:null}` |

## 5. 运行记录与节点结果

运行记录（`POST /runs` 返回值、`/runs/recent` 元素）：

```
{runId, schemeId, flowId, flowName, trigger, status, startedAt, finishedAt, durationMs,
 summary:{total, ok, ng, error, skipped, empty, unsupported}, nodes:[节点结果…], diagnostics:[…],
 incomplete?:{reason, missing}}
```

运行状态优先级：`error` > `incomplete`（队列数据不足，整轮未生效）> `partial`（含 skipped/empty/unsupported）> `ng` > `ok`。

`runs` 表按保留条数自动裁剪：每写入一批记录就只保留最近 `Storage.RUNS_KEEP_DEFAULT = 10000` 条（`GET /runs/recent` 只读最近若干条），不会无限增长。

节点结果：

```
{nodeId, flowId, opId, displayName, instanceNumber, startedAt, finishedAt, durationMs,
 status, reason, okNg, inputs, outputs, intermediates,
 valueTypes:{inputs, outputs, intermediates}, params, warnings, error, edges}
```

- `status`：`ok` / `ng`（`okNg=false`）/ `error` / `skipped`（被禁用或上游失败，`reason` 为 `disabled` / `upstream`）/ `empty`（声明了输出端口但无输出）/ `unsupported`（配方引用了未注册的算子，这一版跑不了）。
- `error`：`{code, message, details}`；循环依赖为 `DAG_CYCLE`，未预期异常为 `OPERATOR_EXCEPTION`，算子未注册为 `UNSUPPORTED_OPERATOR`（配合 `status:"unsupported"`）。
- 上游 `unsupported` 时，下游 `skipped` 的 `reason` 会写明"上游算子未支持（未注册）：<节点>"。
- `summary.unsupported` 统计本轮未支持算子节点数；只要它非 0，运行状态就不会是 `ok`。
- `/state` 里 `/live/nodes/<nodeId>/meta` 的结构：`{nodeId, flowId, flowName, opId, displayName, status, okNg, durationMs, updatedAt, warnings, error, errorCode, runId}`——前端据此判断"未支持算子"（`status:"unsupported"` + `errorCode:"UNSUPPORTED_OPERATOR"`），未运行时 `status:"idle"`、`error`/`errorCode` 为 `null`。
- 端口值序列化：图像 → `{kind:"image", imageId, imageUrl:"/api/v1/frames/<id>", width, height, channels[, overlays]}`；区域列表 → `{kind:"regions", count, truncated, items}`（受 `UIAGENT_MAX_REGIONS_PER_PORT` 截断）；其余为原生标量或 JSON。

## 6. Manifest

`GET /manifest`：

```
{schemaVersion, projectId, sourceName, sizeBytes,
 flows:[{id, name, nodeCount, order, cyclic, diagnostics, executionConnections,
         nodes:[{id, displayName, opId, contractVersion, recipeContractVersion,
                 registryContractVersion, enabled, instanceNumber, supported,
                 params:[{key,label,type,default,min,max,enumValues,description,unit,
                          recipeValue,value,overridden,declared}],
                 inputPorts, outputPorts, intermediatePorts, layout, sourceOverride, edges}]}],
 queues:[{id,name,cacheRows,asyncTrigger,triggerFlowIds,columns}],
 globals:[{name,type,initialValue,comment}],
 devices, receiveEvents, sendEvents, triggers, diagnostics}
```

`supported=false` 表示配方里的算子未在注册表中注册。

## 7. 通信

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/communication/status` | `{tcp:{running, host, port, hostPort, connections, maxConnections, rejected, errors, startedAt, lastReceived, rx, tx, bindError}, bindError, queues:[…]}`。`bindError` 在监听端口绑定失败时给出可读原因（成功时为 `null`），HTTP 服务照常可用 |
| GET | `/communication/queues` | `{queues:[{id,name,depth,cacheRows,asyncTrigger,triggerFlowIds,columns,pushed,taken,dropped}]}` |
| POST | `/communication/send` | `{text}` → `{sent:true, recipients, bytes}` |
| POST | `/communication/simulate-receive` | `{text}` → `{accepted:true, text}`（来源标记 `simulated`） |

细节见 `docs/communication.md`。

## 8. 看板

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/board` | `{draft, published, updatedAt, draftRevision, publishedVersion, versions}`；无草稿/发布版时自动生成默认看板 |
| GET | `/board/draft` | `{draft, revision, updatedAt}`（纯读；草稿为空时 `draft` 为 `null`） |
| GET | `/board/published` | `{published, version}`；从未发布时 `200` 且 `published` 为 `null`、`version` 为 `0` |
| GET | `/board/template` | `{template}`：导出最小模板看板 JSON，**纯读，绝不改动草稿** |
| POST | `/board/default` | 按 Manifest 重新生成默认看板并写入草稿 |
| POST | `/board/template` | 写入最小模板草稿 |
| PUT | `/board/draft` | `{board, recordHistory?}`；校验不通过返回 `BOARD_INVALID`；`recordHistory=true` 时把修改前的草稿压入撤销栈。新文档与当前草稿**规范化后完全相同**时返回 `{board, validation, unchanged:true, revision}`——既不压撤销栈也不重写数据库。返回体含 `revision`（草稿版本号） |
| POST | `/board/validate` | `{board}` → `{ok, errors, warnings}`（不落库） |
| PATCH | `/board/components/{component_id}` | 确定性局部改单卡：`{title?, label?, layout?{x,y,w,h}（只给部分键即与现有 layout 合并）, props?{属性名: 字面量或 {"@path": …}}}`。只合并请求里给出的字段，合并后对整份看板跑一遍校验；校验不过返回 **`422 A2UI_VALIDATION_FAILED`**（`details.errors`），**既不写库也不压撤销栈**；组件不存在 `404 NOT_FOUND`；`props` 不允许改 `id` / `component` / `layout`（`400 BAD_REQUEST`）。成功时走 `save_draft(recordHistory=true, origin=X-Client-Id)` 并广播 `board.draft.updated`，返回 `{board, validation, revision}` |
| POST | `/board/publish` | `{note}` → `{version, board, validation}` |
| POST | `/board/undo` | 弹出草稿撤销栈（容量 50）恢复上一次修改前的草稿，返回 `{board, restoredFrom:"history", remaining, hint, validation}`。撤销栈在 AI 草稿修改、模板导入、默认看板重生成与 `PUT /board/draft{recordHistory:true}` 时压栈；栈空返回 `400 UNDO_EMPTY`，**绝不**静默回退到模板 |
| POST | `/board/rollback` | `{version}` → `{version(新), restoredFrom, board}` |
| GET | `/board/versions` | `{versions:[{version, note, createdAt}]}` |
| GET | `/board/export` | 导出已发布版（无则草稿） |
| POST | `/board/import` | `{document}`，等价于保存草稿（含校验） |
| GET | `/board/messages?source=auto\|draft\|published&surfaceId=board` | `{messages:[A2UI 消息], epoch}` = `createSurface`（`version:"1.0"`、带 `catalogId`）+ `updateDataModel{path:"/live"}`（`state().live`，**不会**出现 `/live/live` 双层）。`source` 缺省优先已发布版、其次草稿；`source=published` 且从未发布过返回 **`404 BOARD_NOT_PUBLISHED`**，绝不静默回退到草稿；`surfaceId` 让编排面与生产面用同一个后端、不同 surface；`epoch` 是方案代次 |

## 9. AI 编排

看板写操作（草稿保存、发布、撤销、回滚、导入、默认重生成、模板写入）都会读取 `X-Client-Id` 请求头或 `clientId` 查询参数作为来源标识（缺省为 `null`），并广播 `board.draft.updated` / `board.published`（见第 10 节），前端据此做回声抑制。

**模型只输出紧凑意图 JSON**，不输出 A2UI 消息、不写组件树、不算坐标、不写绑定路径；流程/节点/端口解析、卡片构造、排版与 `root.children` 同步全部由后端 `uiagent/llm/intent.py` 确定性完成，最终结果一定过 `validate_board_document` 才会返回，因此**绝不会把未过校验的看板写库**。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/ai/prompt` | `{baseRules, catalogInstructions, systemPrompt}`；`systemPrompt` 是意图/操作协议 `INTENT_RULES` |
| POST | `/ai/board` | `{instruction, currentBoard?, save?, history?}` → `{board, validation, attempts, llm, source, reply, appliedCount, diff, unchanged, notes[, saved]}`。`source:"rule"` 表示本地规则编排命中（`attempts:0`、`llm:null`），`source:"llm"` 表示走大模型；`reply` 是中文回执（含被跳过的 widget / 未命中的匹配原因），`appliedCount` 是真实发生变化的卡片数（移动卡片、改标题都算变化），`diff` 为 `{added, removed, changed, total, applied}`，`notes`（仅 `source:"llm"`）是被跳过项的原因列表。`unchanged:true` 表示看板没有任何变化（闲聊、`ops:[]`、所有 widget 都定位不到），此时 `board` 原样返回、`appliedCount=0`，**即使 `save=true` 也不写库、不压撤销栈**（返回 `saved={draft:false, unchanged:true}`）。`save=true` 且有变化时写入草稿并压撤销栈（`saved={draft:true, validation}`）。`history` 为最近几轮 `{role, content}`（最多取最后 6 轮）。网关失败（`LlmError`）最多再重试一次，仍失败返回 **`502 LLM_CALL_FAILED`**；模型输出连续解析/编译/校验不通过返回 **`422 BOARD_GENERATION_FAILED`**（`details.attempts` / `details.lastFailure`） |
| POST | `/ai/chat` | `/ai/board` 的别名：`{message, currentBoard?, save?, history?}`，`message` 映射到 `instruction`，返回体与状态码完全一致 |
| POST | `/ai/ping` | `{prompt?}` → `{llm:{statusCode, model, latencyMs, usage, finishReason}, content}` |

### 意图/操作协议

```jsonc
{"reply":"给用户看的一两句中文说明","ops":[ ... ]}          // 增量模式
{"reply":"…","replace":true,"widgets":[ {...}, {...} ]}   // 全量替换模式（「只看 X」「重新设计看板」）
```

| ops 元素 | 语义 |
| --- | --- |
| `{"op":"add","widget":{…}}` | 新增一张卡片；排版由后端在 12 列网格上找不重叠空位（可加 `"position":"left\|right\|bottom"` + `"target":"<卡片标题或 id>"`） |
| `{"op":"remove","match":{…}}` | 删除匹配到的卡片，一次可删多张 |
| `{"op":"update","match":{…},"set":{…}}` | `set.title` 改标题、`set.widget` 换绑到新节点/端口/类型、`set.layout{x,y,w,h}` 改尺寸位置、`set.position` 移到 `top\|bottom\|left\|right` |
| `{"op":"replace","match":{…},"widget":{…}}` | 就地替换：卡片总数不变，命中卡片的 id 与 layout 原样保留 |
| `{"op":"clear"}` | 清空画布 |
| `ops: []` | 闲聊/提问，看板不变 |

- **widget 语义字段**：`{"kind","flow","node","port","direction","title","w","h"}`。`kind` ∈ `image` / `okNg` / `regions` / `metric` / `text` / `json` / `trend` / `button` / `queue` / `tcp` / `stats`；`metric` 可用 `"global":"ProductTotal"` 绑全局变量；`trend` 用 `{"flow":"…","metric":"verdict\|duration"}`；`button` 用 `{"action":"flow.run\|stats.reset\|param.reset"}`（`param.reset` 必须给 `node`）。
- **match 字段（多条件为「且」）**：`{"index":3,"ids":["kpi_total"],"title":"关键词","flow":"流程名","node":"节点名","kind":"image","component":"VisionImage"}`；`index` 从 1 开始按视觉顺序，负数表示倒数第 N 张。
- **解析容错**：`flow` / `node` / `port` 可写中文显示名或 id，后端做去空格、小写、中文数字↔阿拉伯数字、去尾随「号」等价匹配；指定 `flow` 时只在该流程内找节点。
- **绝不编造**：解析不到流程/节点/端口/全局变量/队列时**跳过该 widget 并在 `reply` 里说明**，看板不产生占位卡片；定位不到卡片时该条 `op` 跳过并在 `reply` 里列出当前可选卡片。
- **未提及卡片逐字段原样保留**：非全量模式下只有 `match` 命中的卡片会改动，其余卡片的 id / 组件 / 属性 / 绑定 / layout 全部不变。

细节见 `docs/a2ui-integration.md` 第 5 节。

## 10. WebSocket

`GET /api/v1/ws?snapshot=true`（`snapshot` 默认 `true`）。

- **Origin**：同源防护与写操作一致（见第 1 节「同源防护」）：无 Origin 放行；Origin 的 `host:port` 必须等于 `Host` / `X-Forwarded-Host` 或命中 `UIAGENT_ALLOWED_ORIGINS`，否则握手直接返回 HTTP 403（`accept()` 之前 `close(4403)`，不升级、不下发任何帧）。
- **服务端 → 客户端**：
  - `{"type":"hello","seq","at","schemeId","running","continuous":{"running","flows"},"draftRevision","publishedVersion"}`
  - `{"type":"snapshot","seq","dataModel": <state.live>}`（连接时一次，客户端发 `{"type":"snapshot"}` 时再发）
  - `{"type":"batch","seq","at","events":[…]}`：事件聚合 20ms 下发，`seq` 单调递增
  - `{"type":"pong","seq","at"}`
  - `{"type":"error","message"}`
- **`seq` 语义**：`seq` 在**发送时**现取，同一连接上严格单调递增，且握手后的第一条 `snapshot` 的 `seq` **必然大于** `hello.seq`（服务端保证，客户端无需为此改去重逻辑；沿用"收到 `seq <= 已见最大值` 就丢弃"即可）。
- **客户端 → 服务端**：`{"type":"ping"}`、`{"type":"snapshot"}`；其它类型返回 `error`（不关闭连接）；非法 JSON 返回 `error`。
- **事件类型**：`run.started`、`node.finished`、`run.finished`、`params.changed`、`source.changed`、`stats.reset`、`continuous.started`、`continuous.stopped`、`tcp.unmatched`、`queue.incomplete`、`board.draft.updated`、`board.published`、`scheme.changed`。
- **方案事件载荷**（在 `batch.events` 里）：
  - `{"type":"scheme.changed","schemeId","epoch"}`：方案被导入/恢复，帧缓存已清空。前端必须立刻作废在途请求与已渲染的旧帧 URL，并重新拉取。
- **看板事件载荷**（在 `batch.events` 里，结构与既有事件一致，不影响 `hello` / `snapshot` / `batch` 本身）：
  - `{"type":"board.draft.updated","schemeId","version","revision","origin","at"}`
  - `{"type":"board.published","schemeId","version","origin","note","at"}`
  - `origin` 是发起方标识（`X-Client-Id` 头或 `clientId` 查询参数，缺省 `null`），前端用它做回声抑制；`version`/`revision` 是草稿修订号，`board.published` 的 `version` 是发布版本号。
  - 编排页对 `board.draft.updated`：`origin` 等于本标签页 client id 时不处理（自己的回声）；其它来源（含 `origin` 为 `null` 的外部 API 写入）在本地没有未保存改动时重新拉取草稿并刷新看板，本地有去抖或在途保存时推迟到保存落地后再同步。
- **瘦身与背压**：批次内 `node.finished` 的节点载荷去掉 `params`；单条消息超过 512 KiB 时降级为最小事件（`type` / `runId` / `flowId` / 节点摘要）；每个订阅者队列上限 256，满了丢最旧一条。

## 11. 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `UIAGENT_DATA_DIR` | `/data` | 数据根目录（SQLite、帧、上传、合成样本） |
| `UIAGENT_DB_PATH` | `<data>/db/uiagent.db` | SQLite 路径 |
| `UIAGENT_EXAMPLES_DIR` | `/app/examples` | 内置示例目录 |
| `UIAGENT_IMAGE_ALLOWED_ROOTS` | `/data/images,/data/assets` | 允许的输入源根目录（逗号分隔） |
| `UIAGENT_TCP_BIND_HOST` | `0.0.0.0` | TCP 绑定地址 |
| `UIAGENT_TCP_PORT` | `5000` | 容器内监听端口，0 表示内核分配 |
| `UIAGENT_TCP_PUBLISH_HOST` | `0.0.0.0` | 宿主机 TCP 映射地址（compose 用 `${UIAGENT_TCP_PUBLISH_HOST}:${UIAGENT_TCP_HOST_PORT}:${UIAGENT_TCP_PORT}`） |
| `UIAGENT_TCP_HOST_PORT` | `15088` | 宿主机映射端口（写入 `/communication/status` 的 `hostPort`，前端与外部设备按此连接） |
| `UIAGENT_TCP_MAX_CONNECTIONS` | `16` | 连接上限 |
| `UIAGENT_TCP_IDLE_TIMEOUT_S` | `300` | 空闲超时 |
| `UIAGENT_TCP_MAX_LINE_BYTES` | `65536` | 单行上限 |
| `UIAGENT_ALLOWED_ORIGINS` | 空 | 额外允许的 Origin（同源判定之外的补充）；同源请求不需要配置 |
| `UIAGENT_LLM_BASE_URL` | 空 | OpenAI 兼容网关地址 |
| `UIAGENT_LLM_API_KEY` | 空 | 密钥（只进请求头，响应与日志脱敏） |
| `UIAGENT_LLM_MODEL` | 空 | 模型名 |
| `UIAGENT_LLM_ALLOWED_HOSTS` | 空（fail-closed，全部拒绝） | 网关主机白名单 |
| `UIAGENT_LLM_TIMEOUT_S` | `180` | 网关超时 |
| `UIAGENT_LLM_MAX_TOKENS` | `8192` | 默认 `max_tokens` |
| `UIAGENT_MAX_WORKERS` | `4` | 同时运行的流程上限 |
| `UIAGENT_FRAME_MAX_COUNT` | `1024` | 帧缓存条数上限 |
| `UIAGENT_FRAME_MAX_BYTES` | `268435456` | 帧缓存字节上限 |
| `UIAGENT_MAX_REGIONS_PER_PORT` | `500` | 单端口区域条数上限 |
| `UIAGENT_MAX_UPLOAD_BYTES` | `20971520` | 单文件上传上限 |
| `UIAGENT_MAX_UPLOAD_FILES` | `2000` | 单次上传文件数上限 |
| `UIAGENT_QUEUE_TRIGGER_DEBOUNCE_MS` | `150` | 队列异步触发去抖 |
| `UIAGENT_QUEUE_RECEIVE_TIMEOUT_MS` | `200` | `receive-data` 等待超时 |
| `UIAGENT_CONTINUOUS_MIN_INTERVAL_MS` | `200` | 连续运行最小间隔 |
| `UIAGENT_BOARD_VERSION_KEEP` | `50` | 看板版本保留数 |

宿主机端口（`docker-compose.yml`）：`UIAGENT_HTTP_HOST_PORT`（默认 18188，绑定 `127.0.0.1`）、`UIAGENT_TCP_HOST_PORT`（默认 15088，绑定 `UIAGENT_TCP_PUBLISH_HOST`）、`UIAGENT_WEB_HOST_PORT`（默认 5188，绑定 `UIAGENT_WEB_PUBLISH_HOST`）。compose 不硬编码 TCP 容器端口，容器内固定 5000。
