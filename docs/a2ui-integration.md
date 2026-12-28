# 官方 A2UI 集成与 LLM 编排

M1 只使用官方 Python 包，不自研协议实现：

| 包 | 版本 | 用途 |
| --- | --- | --- |
| `a2ui-core` | 0.10.0 | Catalog 模型（`a2ui.core.Catalog` / `Catalog.from_json`）与官方校验（`a2ui.utils.validate_payload`） |
| `a2ui-agent-sdk` | 0.15.0 | 提示词生成与模型输出解析（`a2ui.agent.DirectJsonFormat` / `DirectJsonParser` / `RawA2uiPart` / `to_message_dicts`） |

协议版本 `1.0`（`a2ui/catalog.py: PROTOCOL_VERSION`），Catalog id `https://uiagent.local/catalogs/vision/v1`。

## 1. 官方 API 要点

`uiagent/a2ui/catalog.py` 是唯一接触官方包的地方：

- `Catalog.from_json(schema)`：把自定义 Catalog JSON 载入官方 Catalog 对象；`catalog_id()` 返回 `catalog.id or CATALOG_ID`。
- `DirectJsonFormat([catalog]).prompt_generator`：`generate_base_rules()` + `generate_catalog_instructions()`，拼成系统提示词（`GET /api/v1/ai/prompt` 可直接取回这三段）。
- `DirectJsonParser([catalog])`：`unwrap(text)` 取出 `<a2ui-json>` 块（只处理 `is_final` 且内部为 `RawA2uiPart` 的块），`compile(part.a2ui_raw, is_final=True)` 编译为官方消息对象，`to_message_dicts(...)` 转成可 JSON 序列化的消息数组。
- `validate_payload([catalog], messages)`：按渲染端视角校验一批消息；官方异常统一包装为 `A2uiError("A2UI_VALIDATION_FAILED")`。

官方校验只覆盖信封与 Catalog 声明，**不拒绝**未知属性、布局越界和卡片重叠，所以另写了 `a2ui/validator.py` 补齐（见第 3 节）。

## 2. 自定义视觉 Catalog

`src/uiagent/a2ui/catalog/vision_catalog.json`（随包分发，`pyproject.toml` 的 `[tool.setuptools.package-data]` 声明），9 个组件：

| 组件 | 必填属性 | 其它属性 |
| --- | --- | --- |
| `BoardGrid` | `component`、`children` | `columns`、`rowHeight` |
| `VisionImage` | `component`、`title`、`imageId`、`layout` | `imageUrl`、`overlays`、`showOverlays`、`caption`、`status` |
| `RegionTable` | `component`、`title`、`rows`、`layout` | `columns`、`maxRows` |
| `KpiValue` | `component`、`label`、`value`、`layout` | `unit`、`subtext`、`tone` |
| `OkNgLamp` | `component`、`label`、`value`、`layout` | `subtext` |
| `TextValue` | `component`、`label`、`text`、`layout` | `multiline` |
| `JsonValue` | `component`、`label`、`value`、`layout` | `maxDepth` |
| `TrendChart` | `component`、`label`、`values`、`layout` | `maxPoints`、`unit` |
| `ActionButton` | `component`、`label`、`action`、`layout` | `disabled` |

根组件必须且只能是 `id == "root"` 的 `BoardGrid`，其余组件全部挂在 `root.children` 里。

## 3. 看板文档与双重校验

看板文档（`.imui.json` 结构，`a2ui/protocol.py: board_document`）：

```
{formatVersion, protocolVersion, catalogId, surfaceId, title, note, components, createdAt, updatedAt}
```

`validate_board_document(board, manifest=None)` = 自定义严格校验 + 官方消息校验，任一不过即 `ok=false`：

- 组件 id 必须是 UAX#31 标识符（`^[A-Za-z_][A-Za-z0-9_]*$`）且不重复；组件类型必须在 Catalog 里；属性必须是 Catalog 声明属性 + 信封属性（`id` / `component` / `@catalogId` / `@accessibility` / `@metadata`）；必填属性齐全。
- 绑定：`{"@path": ...}` 必须以 `/live/` 开头；出现 `@call` 一律 `FUNCTION_CALL_FORBIDDEN`。
- 可绑定属性（`imageId` / `imageUrl` / `overlays` / `rows` / `values` / `value` / `text`）用字面量时给 `LITERAL_VALUE` 警告（不阻断）。
- `ActionButton.action.event.name` 只能取 `flow.run` / `stats.reset` / `param.reset`。
- 布局：12 列网格，`x∈[0,11]`、`w∈[1,12]`、`x+w<=12`、`y>=0`、`h∈[1,24]`，整数；任意两张卡片不得重叠（`LAYOUT_OVERLAP`）。
- 结构：必须有且只有一个 `root`（`BoardGrid`），`children` 引用必须存在，未被引用的组件报 `COMPONENT_UNREACHABLE`。
- **实时绑定存在性与类型校验（传入 `manifest` 时启用）**：`/live/nodes/<nodeId>/(inputs|outputs|intermediates)/<portId>`、`/live/queues/<queueId>`、`/live/globals/<name>`、`/live/trends/...` 会按当前 Manifest 逐个核对——节点/端口/队列/全局变量不存在报 `BINDING_TARGET_MISSING`，路径形状不认识报 `BINDING_PATH_UNKNOWN`，目标属性与端口 `valueType` 不兼容报 `BINDING_TYPE_MISMATCH`（`details` 里带 `prop` 与 `valueType`）。所有写看板的入口（`/board/validate`、`/board/draft`、`/board/publish`、`/board/import`、默认看板生成与 AI 编排）都会传入当前 Manifest。

`BoardService`（`a2ui/board.py`）：`ensure_default`（按 Manifest 自动生成默认看板）、`save_draft`（`recordHistory=true` 时把上一份草稿压入 SQLite 撤销栈，容量 `DRAFT_HISTORY_KEEP = 50`；新文档与当前草稿规范化后完全相同时直接返回 `unchanged:true`，既不压栈也不重写数据库）、`publish`、`undo`（弹出撤销栈顶并写回草稿，栈空抛 `UNDO_EMPTY` → HTTP 400）、`rollback`（回滚到指定版本并发布为新版本）、`export` / `import_board`、`template`（纯读导出最小模板）。**保存、发布、回滚都会先校验，不通过一律拒绝落库**；版本按 `UIAGENT_BOARD_VERSION_KEEP` 保留。写操作成功后广播 `board.draft.updated` / `board.published`（带 `origin` 来源标识，见 `docs/api-contract.md` 第 10 节）。

## 4. 绑定路径（实时数据模型）

前端按 `GET /api/v1/state` 的 `live` 解析 `{"@path": ...}`：

| 路径 | 内容 |
| --- | --- |
| `/live/nodes/<nodeId>/meta/status` | 节点状态（`idle` / `ok` / `ng` / `error` / `skipped` / `empty` / `unsupported`）；`meta.errorCode` 为 `UNSUPPORTED_OPERATOR` 时表示该算子未注册 |
| `/live/nodes/<nodeId>/inputs/<portId>` | 节点输入端口值 |
| `/live/nodes/<nodeId>/outputs/<portId>` | 节点输出端口值（图像为 `{kind, imageId, imageUrl, width, height, channels[, overlays]}`，区域为 `{kind:"regions", count, truncated, items}`） |
| `/live/nodes/<nodeId>/outputs/<portId>/imageId \| imageUrl \| overlays \| items` | 图像/区域子字段 |
| `/live/nodes/<nodeId>/intermediates/<portId>` | 中间产物 |
| `/live/globals/<name>` | 全局变量 |
| `/live/queues/<queueId>` | 队列快照 |
| `/live/stats` | 运行统计 |
| `/live/trends/verdict:<flowId>`、`/live/trends/duration:<flowId>` | 判定趋势（1=OK，0=NG，-1=异常）与耗时趋势 |
| `/live/trendPoints/<flowId>` | 趋势原始点 |

## 5. AI 编排（本地规则优先，LLM 意图兜底）

`POST /api/v1/ai/board` 先走 `llm/rules.py` 的本地规则，命中就直接改看板（`attempts=0`、`llm=null`、`source="rule"`），未命中才调用大模型（`source="llm"`）。

### 5.1 本地规则编排

`llm/rules.py::apply_rules(instruction, manifest, current_board)` 只覆盖**高置信度单一意图**：纯新增（按关键词识别方向/类型，如「把焊接面的区域数量加到看板」）、并排对比、纯删除、清空；其余一律返回 `None` 交给意图编排器。

- **否定删除/清空优先判定**：「不要删除」「别删」「不要删」「勿删」「无需删除」「不要清空」「别清空」等**在匹配任何删除/清空动作之前**先判定（覆盖整句，如「不要删除 焊接面」），命中即返回 `None`，绝不误删卡片。
- **混合与改绑一律上抛**：指令里同时出现删除与新增（「删除第 1 张卡片并加上二值化的图像」）、或命中 `MODIFY_MARKERS`（「改成/换成/替换/移动/放大/缩小/调整/只看/只保留/重新设计/重排/整理/改名/修改」）时整体返回 `None`——本地规则绝不半执行。
- **结构化删除**：点名了节点（或「流程 + 组件类型」/「组件类型 + 量词」）时才按 `COMPONENT_KEYWORDS` 删对应组件，避免误删无关卡片。
- **卡片差异按整张卡片算**：`_card_signature` 用规范化后的完整组件字典（含 `layout` 与 `title` / `label` 文本），因此**移动卡片、改标题都算一次调整**，回执里的「调整 N」与 `appliedCount` 与真实变化一致。
- 单条指令最多新增 `MAX_CARDS_PER_INSTRUCTION = 6` 张卡片，产出同样走 `validate_board_document`，校验不过就放弃规则结果。

### 5.2 LLM 通道：意图/操作协议

模型**不输出 A2UI 消息、不写组件树、不算坐标、不写绑定路径**，只输出一个紧凑意图 JSON（`INTENT_RULES` 里有 10 条硬性规则与 6 个 few-shot 示例）：

```jsonc
{"reply":"给用户看的一两句中文说明","ops":[ ... ]}          // 增量模式
{"reply":"…","replace":true,"widgets":[ {...}, {...} ]}   // 全量替换模式
```

| ops 元素 | 语义 |
| --- | --- |
| `{"op":"add","widget":{…}}` | 新增一张卡片（排版由后端找不重叠空位） |
| `{"op":"remove","match":{…}}` | 删除匹配到的卡片（可一次删多张） |
| `{"op":"update","match":{…},"set":{…}}` | 改标题 / 换绑 / 改布局（`set.title` / `set.widget` / `set.layout` / `set.position`） |
| `{"op":"replace","match":{…},"widget":{…}}` | 就地替换：卡片数不变，id 与 layout 原样保留 |
| `{"op":"clear"}` | 清空画布（只有用户明确要求「清空」才用） |
| `ops: []` | 闲聊/提问：看板保持不变（`appliedCount=0`、`unchanged=true`） |

- **widget 语义字段**：`{"kind","flow","node","port","direction","title","w","h"}`。`kind` 取 `image` / `okNg` / `regions` / `metric` / `text` / `json` / `trend` / `button` / `queue` / `tcp` / `stats`；`metric` 可用 `"global":"ProductTotal"` 绑全局变量，`trend` 用 `{"flow":"…","metric":"verdict|duration"}`，`button` 用 `{"action":"flow.run|stats.reset|param.reset"}`（`param.reset` 必须给 `node`）。
- **match 字段（多条件为「且」）**：`{"index":3,"ids":["kpi_total"],"title":"关键词","flow":"流程名","node":"节点名","kind":"image","component":"VisionImage"}`；`index` 从 1 开始按视觉顺序，负数表示倒数第 N 张。

### 5.3 后端确定性编译（`uiagent/llm/intent.py`）

1. `parse_intent_text`：剥掉 `<think>…</think>`，逐个候选片段（```json 围栏、裸 JSON、夹散文、前置非 JSON 片段）解析，只接受带 `ops` / `widgets` / `reply` / `replace` 之一的对象。
2. **流程/节点/端口解析**：`resolve_flows` / `resolve_nodes` / `resolve_port` 做去空格、小写、中文数字→阿拉伯数字、去尾随「号」等价匹配，节点键 = 显示名 / 去序号基名 / id；指定 `flow` 时只在该流程内找；端口可写 id 或中文 label，省略时按 `kind` 的类型偏好自动挑。
3. **绝不编造**：解析不到流程/节点/端口/全局变量/队列时**跳过该 widget 并把原因写进 `reply`**，看板不产生占位卡片。
4. **未提及卡片逐字段原样保留**：非全量模式下只有 `match` 命中的卡片会被改动，其余卡片的 id / 组件 / 属性 / 绑定 / layout 全部不变（模型不重抄）。
5. **排版由后端算**：新增卡片在 12 列网格上找不重叠空位（`position`/`target` 支持「放到某卡旁边/最下面」）；`update` 改布局产生重叠时保持用户指定的目标卡优先，其余受影响卡片按视觉顺序确定性重排，仍冲突则整板货架式重排。
6. **`root.children` 同步**：每次编译后按最终卡片列表重建 children，不会留下 `CHILD_MISSING` / `COMPONENT_UNREACHABLE`。
7. **最终统一校验**：结果一定过 `validate_board_document(doc, manifest)`（官方校验 + 自定义严格校验 + 活绑定校验）。`appliedCount == 0` 时**原样返回传入的看板对象**并置 `unchanged=true`，存储层据此不写库、不压撤销栈。

### 5.4 网关、重试与错误映射

`uiagent/llm/gateway.py`：OpenAI 兼容 `/chat/completions`。

- **SSRF 防护**：主机白名单 fail-closed——`UIAGENT_LLM_ALLOWED_HOSTS` 未配置即全部拒绝；只允许 http/https；URL 不允许带凭据。
- **密钥**：`Authorization: Bearer` 只在请求头里；错误体与响应文本经过 `_scrub` 把 key 替换成 `***`；`to_public_dict()` 只暴露 `statusCode` / `model` / `latencyMs` / `usage` / `finishReason`，任何接口响应都不含密钥。
- **错误码**：`LLM_NOT_CONFIGURED`、`LLM_URL_INVALID`、`LLM_HOST_NOT_ALLOWED`、`LLM_TIMEOUT`、`LLM_TRANSPORT_ERROR`、`LLM_HTTP_ERROR`、`LLM_BAD_JSON`、`LLM_EMPTY_CHOICES`、`LLM_EMPTY_CONTENT`。
- **超时与输出**：`UIAGENT_LLM_TIMEOUT_S`（默认 180 秒）、`UIAGENT_LLM_MAX_TOKENS`（默认 8192）。

`uiagent/llm/orchestrator.py::generate(instruction, manifest, current_board=None, max_attempts=2, history=None)`

1. 系统提示词 = `INTENT_RULES`（意图/操作协议 + 硬性规则 + few-shot）。
2. 用户消息 = 「可用流程与节点」摘要（`build_manifest_digest`）+ 「当前看板」摘要（`summarize_board`，按视觉顺序列 index / id / 组件 / 标题 / 绑定 / layout）+ 用户指令；`history`（最近几轮 `{role, content}`，最多取最后 `MAX_HISTORY_TURNS = 6` 轮，单条截断 `MAX_HISTORY_CHARS = 2000`）插在系统提示词与本轮指令之间。
3. 调网关（`temperature=0.1`）→ `parse_intent_text` → `compile_intent` → `validate_board_document`。
4. 失败则重试，**最多 2 次**：解析失败（`stage=parse`）时**不回灌**上一次文本，只发「没有可用的意图 JSON 对象」+ 输出要求 + `INTENT_RETRY_SKELETON`；编译/校验失败时才把上一次输出与失败详情一起作为 `feedback` 追加。
5. **错误映射**：网关失败（`LlmError`）最多再重试一次（`MAX_GATEWAY_CALLS = 2`），仍失败**原样抛出**，由 `api/errors.py` 映射为 HTTP **502**（`LLM_CALL_FAILED` 等），绝不会被包成 400 的 `A2uiError`；解析/编译/校验连续失败抛 `BOARD_GENERATION_FAILED` → HTTP **422**（`details.attempts` / `details.lastFailure`），**不写存储**。

### 5.5 接口

| 接口 | 说明 |
| --- | --- |
| `GET /api/v1/ai/prompt` | 返回 `baseRules` / `catalogInstructions` / `systemPrompt`（= `INTENT_RULES`） |
| `POST /api/v1/ai/board` | `{instruction, currentBoard?, save?, history?}` → `{board, validation, attempts, llm, source, reply, appliedCount, diff, unchanged, notes[, saved]}`；`save=true` 且已有方案时写入草稿（带撤销记录），`unchanged=true` 时返回 `saved={draft:false, unchanged:true}` 且**不写库** |
| `POST /api/v1/ai/chat` | `/ai/board` 的别名：`{message, currentBoard?, save?, history?}`，`message` 映射到 `instruction` |
| `POST /api/v1/ai/ping` | 真实调用一次网关，`{llm:{statusCode, model, latencyMs, usage, finishReason}, content}` |

## 6. 前端接入（`frontend/`）

前端不实现任何 A2UI 协议，全部使用官方 JS 包：

| 包 | 版本 | 用途 |
| --- | --- | --- |
| `@a2ui/web_core` | 0.19.1 | `Catalog` / `MessageProcessor` / `ActionPayload` |
| `@a2ui/react` | 0.17.3 | `A2uiSurface` / `createComponentImplementation` / `useNodeView` / `useSignalValue` |
| `react` / `react-dom` | 18.3.1 | 渲染 |

- **目录一致性**：`src/generated/vision_catalog.json` 由 `backend/src/uiagent/a2ui/catalog/vision_catalog.json` 生成（`frontend/Dockerfile` 构建时从后端拷贝），`src/a2ui/catalog.ts` 只读这份 JSON 里的 `catalogId` / `protocolVersion` / 组件名，vitest 断言注册表组件名与 JSON 完全一致。
- **注册表**：`src/a2ui/registry.tsx` 用 `createComponentImplementation({name, schema}, View)` 注册 9 个组件，schema 用官方 `v1_0` 辅助函数（`dynamicString()` / `dynamicValue()` / `childList()` …）声明。
- **surface**：`src/a2ui/boardSurface.ts` 封装官方 `MessageProcessor`（`surfaceId` 由调用方给：编排页 `board`，生产页 `board-prod`），把后端 `GET /board/messages` 返回的消息原样交给处理器；后续只发 `updateComponents`（只带变化组件，卡片原地更新不重挂）与 `updateDataModel{path:"/live"}`；**增量路径是删除安全的**——新组件列表里只要有已渲染 id 消失，就整份走 `replaceComponents` 重建，被删卡片不会残留在官方组件模型与 DOM 里。结构整体替换（AI 编排结果、模板导入、撤销/回滚、默认重生成、外部草稿同步）一律显式调用 `replaceComponents`：重建 surface 后把当前 `/live` 原样写回，避免整版闪空。同一份原始组件还会建立「卡片 → 绑定节点」索引，并结合 `/live/nodes/<id>/meta` 与清单里 `supported=false` 的节点给出「未支持算子」提示（`cardNodeId` / `nodeAlert` / `setUnsupportedNodes`）。
- **绑定格式**：官方 v1.0 绑定就是 `{"@path": "/live/..."}`，实时数据通过 `updateDataModel{surfaceId, path:"/live", value}` 写入，已与 `@a2ui/web_core@0.19.1` 源码核对，后端无需改动。
- **实时**：WebSocket `/api/v1/ws?snapshot=false` 只做事件通知（seq 单调递增，乱序/重复直接丢弃），数据变更走 `GET /state` 并按 ~90ms 合并；`/live` 单次更新超过 150KB 时按节点子树分片，保证同一节点的 `imageId` / `imageUrl` / `overlays` / `meta.status` 原子到达。
- **回声抑制**：每个标签页在 sessionStorage 生成稳定的 client id，所有请求都带 `X-Client-Id`；`board.draft.updated` / `board.published` 事件里 `origin` 与自己相同时不重复处理。编排页对其它来源（含 `origin` 为 `null` 的外部 API 写入）的 `board.draft.updated` 会重新拉取草稿并刷新 surface：本地有去抖未触发或在途保存时先推迟，等保存落地再同步；拉取期间本地又改动（revision 变化）则本次结果作废，避免旧响应盖掉新状态。
- **编辑态**：只有 `BoardEditContext.editMode === true` 才渲染拖拽、缩放、✎、⚙、✕；布局改动先乐观更新界面，400ms 去抖后 `PUT /board/draft`（`recordHistory:true`），校验失败回滚并提示。结构改动（增删卡片、✎ 改绑定、自动整理）先 `POST /board/validate`，通过后立即 `PUT /board/draft`，并**先取消尚未触发的去抖保存**——去抖任务只在触发时读取最新草稿、且仅当本地 revision 未再变化时才回滚，杜绝旧快照覆盖新草稿。✎ 遇到端口 `valueType` 与当前组件不兼容时按 `componentForValueType` 自动换组件重绑（保留卡片 id / layout / 标题），无法映射时直接阻止保存并说明原因。绑定不在节点端口上（全局变量 / 队列 / 趋势）的卡片，✎ 弹窗默认不预选端口，用户不动下拉框直接保存时保留原绑定、只改标题；一旦改动任一下拉框才按新端口重新绑定。
- **AI 回执**：只有最新一条回执带「撤销」按钮，撤销走服务端 `POST /board/undo`，不用旧快照直接覆盖当前草稿；网关 502 与校验 422 都翻译成中文原因（含 `details.attempts` / `details.lastFailure`）。
- **生产模式**：单独挂载 `ProductionPage`（编排 chrome 不挂载），surfaceId 用 `board-prod`，读 `source=published` 的消息，3 秒轮询兜底。从未发布时 `GET /board/messages?source=published` 返回 `404 BOARD_NOT_PUBLISHED`，页面进入干净的「尚未发布看板」态——不渲染默认看板、不显示版本徽标。一键发布成功后直接带刚发布的快照进入生产监控；`board.published` 事件（`origin` 不是自己且版本更高）会触发生产页重拉。

