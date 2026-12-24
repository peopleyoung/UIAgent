# UIAgent 工程架构与实现设计

文档版本 R3，核查日期 2026-12-23。对应 UIAgent 方案导入与自然语言生成式监控前端设计及后续 M1–M4。

本文规定首版的实现、测试和代码审查基线。标为“实测”的内容来自本次只读核查，标为“约定”的内容是待开发实现的工程契约。本文不表示功能已经实现或依赖已经安装。后续变更须更新本文及对应测试，禁止通过实现中的隐式行为改变契约。R2 收口了 R1 审查问题，R3 定点收口 R2-H1/H2、M1–M4 与 L1–L4，并把 R1 第 4 节测试缺口下沉到 M1–M4 验收。

## 1. 项目目标、范围与关键决策基线

### 1.1 产品目标与范围

- 独立 Web 应用导入 `schemaVersion=6` 的 `.improject`，解析可观察输出、运行能力和可调参数。
- Python、FastAPI、OpenCV、NumPy、asyncio 和 WebSocket 执行真实图像算法、DAG、内存队列、全局变量和 TCP Server。
- React、TypeScript、Vite 工作台承载 A2UI v1.0。基础 Catalog 与工业扩展 Catalog `https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json`（下称 vision Catalog）共同提供 HMI。
- UIAgent 通过兼容 OpenAI 协议的内网网关将自然语言转换为经过校验的 A2UI 页面与 Binding Spec。
- 支持运行结果、白名单执行与统计清零、在线调参、预览重跑、方案导出、多轮页面修改、可视化微调、Undo/Redo、版本回滚和 `.imui.json` 模板导入导出。
- 缺少真实图片时运行确定性合成图，明确显示 synthetic 来源。算法仍执行 OpenCV 真实计算。
- 首版完整覆盖本样本实际出现的 14 类算子。历史实例编号表中出现但没有节点实例的算子不计入支持范围。未知算子可以保真导入和查看，禁止启动涉及它的流程。
- 不实现相机 SDK、PLC 专有协议、VisionMaster 私有二进制格式兼容或多实例分布式执行。导入格式为本次 JSON 样本所示的 `.improject`。

### 1.2 本次交付与权限基线

仓库 `/home/hdzk/YangS01/UIAgent` 实测为 `refs/heads/main`，HEAD 尚不存在，初始工作区无文件。origin 为 `https://github.com/peopleyoung/UIAgent.git`。本次只修订本文件。示例文件只读核验，不修改。XVision 只读核验，不创建 worktree，不生成源码，不执行提交、推送、PR 或远端写操作，不安装包和修改全局环境。

开发采用单智能体模式。本文的开发、测试与审查步骤均由主智能体直接执行。

### 1.3 本机环境核查报告

实测机器为 Linux x86_64。核查覆盖 PATH 解释器及 `uv python list --only-installed` 列出的 3.11、3.12 基础解释器，没有扫描其他项目的隔离环境，没有激活或复用其他项目环境。

| 对象 | 实测结果 | 工程建议 |
| --- | --- | --- |
| 默认 `python` / `python3` | 3.8.10，`/usr/bin/python3` | 不作为本项目解释器 |
| 已有 Python 3.12 | 3.12.13，`/home/hdzk/.local/bin/python3.12`，指向 uv 已有解释器 | 复用此解释器创建项目局部 `.venv` |
| 已有 Python 3.11 | 3.11.15，uv 管理的已安装解释器 | 可作为后备，首版锁定 3.12 |
| `venv` | 三个解释器均有模块，系统 3.8 无 `ensurepip`，3.11/3.12 有 `ensurepip` | 使用已有 uv 建立环境，避免系统 venv 的 pip 引导问题 |
| uv | 0.11.27 | 使用项目锁文件，禁止隐式下载新解释器 |
| conda | PATH 中不存在 | 不依赖 conda |
| 默认 Python 的包 | NumPy 1.24.4 可导入，cv2 不可导入，opencv-python、opencv-python-headless、fastapi、uvicorn、openai 均未安装 | 不将系统 NumPy 当作项目依赖 |
| 3.11/3.12 基础环境中的包 | 上述六个分发包均未安装，NumPy 也未安装 | M1 在项目环境中安装和锁定 |
| Node.js | v22.23.1 | 满足当前前端工具链的基础版本要求 |
| npm | 10.9.8 | 作为唯一包管理器并提交 package-lock.json，提交须另获授权 |
| yarn / pnpm | 1.22.22 / 10.28.2 | 已存在，本项目无需安装 |

本次未执行包安装、依赖求解、构建或导入 A2UI 运行时，不能据此宣称端到端运行已通过。M1 的 Python 依赖基线固定为 `a2ui-core==0.10.0`、`a2ui-agent-sdk==0.15.0`、`opencv-python-headless`、numpy、fastapi、pydantic、jsonschema、pytest、pytest-asyncio、`python-multipart`、`uvicorn[standard]`、`websockets` 与 `httpx`。不同时安装两个 OpenCV 分发包，M1 生成可重复锁文件。

### 1.4 A2UI 发布物与选型实测

通过 `npm view`、npm Registry 元数据与 tarball 只读检查，以及 PyPI JSON 与 wheel 文件清单只读检查得到以下结果。版本指分发包版本，不等同于协议版本。

| 分发包 | 当前 latest 实测 | v1.0 证据 | 限制与结论 |
| --- | --- | --- | --- |
| `@a2ui/web_core` | 0.19.0 | 发布包含 `./v1_0`、`./catalogs/basic/v1`、v1.0 Schema 与处理适配器，120 个路径含 v1_0 | 直接使用并精确锁版本 |
| `@a2ui/react` | 0.17.2 | 包根导出 `A2uiSurface`、`createComponentImplementation`，基于通用 SurfaceModel 渲染，参考仓库有 v1.0 Surface 集成测试 | v1.0 从包根导入，没有 `@a2ui/react/v1_0` 导出，不因缺少该目录判定不支持 |
| `a2ui-core` | 0.10.0 | wheel 含 `a2ui/core/schema/v1_0`、`basic_catalog/v1_0`、`processing/adapters/v1_0.py` | Requires-Python ≥3.10，直接使用 |
| `a2ui-agent-sdk` | 0.15.0 | wheel 含 `a2ui/builder/v1_0` 和 direct_json 推理格式支持 | Requires-Python ≥3.10，要求 a2ui-core ≥0.10.0 且 <0.11.0，直接使用 |

`@a2ui/react@0.17.2` 声明 Node ≥18，React / react-dom peer 为 ^17、^18 或 ^19，依赖 `@a2ui/web_core ^0.19.0` 与 zod ^4.6.6。首版选 React 19，M1/M2 锁文件将 zod、React 和所有传递依赖固定。Python agent SDK 要求 pydantic ≥2.12，需同 FastAPI 一起求解兼容版本。

**选型结论为直接安装以上 npm/PyPI 发布包并锁定版本，保留薄的项目适配模块。** 不自建 A2UI 消息处理器、动态绑定解释器或 Python 协议运行时。A2UI 的目标兼容口径为固定 v1.0 Schema、固定 Catalog 及固定版本包的协议一致性，需通过 M1/M2 合规测试证明，不能仅凭当前只读核查声称已验证“100%”。

参考仓库只读冻结为 `peopleyoung/a2ui@918498f292a16bbe205b2b3df3725002d46cf17b`，许可证 Apache-2.0。Schema 位于 `specification/v1_0/json/`，基础 Catalog 位于 `catalogs/basic/v1/catalog.json`，React 入口和测试位于 `typescript/renderers/react/`。Registry 包关联上游 `a2ui-project/a2ui`，分叉仓库与发布物的全部内容一致性尚未证明。M1 对冻结 Schema 与实际发布包跑合规用例，如发现差异，先固定能通过相同样例的包版本并记录差异，禁止无声改写协议。引用 Schema 采用本地固定副本及 Apache-2.0 归属，运行期不从公网拉取 Schema。

查询可复现入口为 `npm view '@a2ui/web_core' version exports --json`、`npm view '@a2ui/react' version dependencies peerDependencies --json`、`https://pypi.org/pypi/a2ui-core/json`、`https://pypi.org/pypi/a2ui-agent-sdk/json`，以及冻结提交下的 `python/a2ui_core/pyproject.toml`、`python/a2ui_agent/pyproject.toml`。本报告记录查询时结果，不允许 M1 用浮动 latest 代替锁定。

## 2. 总体架构与仓库目录规划

### 2.1 模块与数据流

```text
浏览器工作台 / 产线 HMI
  ├─ 方案浏览器、图片集、通信监控、配置面板
  ├─ UIAgent 对话、统一编辑状态、版本历史
  └─ 官方 MessageProcessor + A2uiSurface + basic/v1 + 工业 Catalog
             │ HTTP + WebSocket，同源会话
FastAPI 单实例进程
  ├─ SchemeService → 原始 JSON 保真树 + Capability Manifest
  ├─ EngineService → DAG 调度 + Operator Registry + 线程池视觉计算
  │                    ├─ FrameStore / RegionSet
  │                    ├─ QueueCoordinator / VariableStore
  │                    └─ asyncio TCP Server / 通信日志
  ├─ BindingService → 运行输出到 A2UI DataModel，受控动作到 EngineService
  ├─ UIAgentService → OpenAI 兼容网关 / 规则生成器 / 四道校验
  └─ DocumentService → 模板、对话、版本与本地 SQLite / 资产目录
```

模块外部接口采用少量业务操作。`SchemeService.import/export/manifest` 封装格式差异，`EngineService.trigger/control/patchParameters` 封装调度和副作用，`DocumentService.transact/rollback` 封装版本管理。REST、TCP 和生成页面均经过同一 EngineService 验权与调度入口。

首版每个后端实例仅有一个引擎调度所有者。禁止 `uvicorn --workers >1` 和运行中热重载，避免重复 TCP 监听与队列分裂。视觉算子在有界线程池执行，asyncio 事件循环只负责调度和 I/O。OpenCV 每任务的内部线程数限制为 1，初始池上限 3，可配置并受压测验证。

### 2.2 目标目录与文件职责

下表为后续开发规划，本次不创建这些源码文件。

```text
backend/
  pyproject.toml, uv.lock
  src/uiagent/
    app.py, config.py
    schemes/parser.py, manifest.py, identity.py, parameter_schema.py
    engine/service.py, dag.py, state.py, registry.py, values.py
    engine/operators/{image,regions,logic,text,io}.py
    engine/queues.py, variables.py, frames.py, preview.py
    communication/tcp_server.py, framing.py, routing.py
    assets/path_mapping.py, uploads.py, synthetic.py
    a2ui/protocol.py, catalog.py, bindings.py, validation.py
    a2ui/catalogs/basic/v1/, a2ui/catalogs/vision/v1/, a2ui/common_types.json
    agent/gateway.py, prompts.py, orchestrator.py, fallback.py
    documents/store.py, transactions.py, templates.py
    api/{schemes,engine,parameters,assets,agent,documents,settings,events,sessions}.py
  tests/{unit,integration,conformance}/
frontend/
  package.json, package-lock.json, vite.config.ts
  src/app/, features/{scheme,engine,assets,communication,settings}/
  src/a2ui/{processor,catalog,bindings}/
  src/a2ui/catalogs/{basic/v1,vision/v1}/
  src/catalog/vision/{GridLayout,VisionImageView,OkNgLamp,KpiMetricTile,
    TrendChart,InspectionTable,CommStatusBadge,TriggerButton,ParamControlPanel}.tsx
  src/editor/{store,commands,history,properties,grid}/
  src/agent/, src/api/, tests/{unit,integration}/
examples/02_定子_全局触发_TCP_算法示例版.improject
docs/architecture-and-implementation-plan.md
schemas/{a2ui/v1_0,basic/v1,vision/v1,manifest,binding,template}/
tests/e2e/, scripts/{dev,smoke}/
docker/{backend.Dockerfile,frontend.Dockerfile,nginx.conf}/
docker-compose.yml, docker-compose.test.yml, .env.example
```

运行数据默认位于用户数据目录 `~/.local/share/uiagent/`，含 SQLite、上传资产、模板与快照。项目目录不写入运行期缓存或真实凭据。二进制帧仅放有界内存，持久图片集通过不透明 ID 引用。SQLite 使用事务与 schema migration，保存方案修订、文档修订、脱敏配置和有限对话，不保存 API Key。内存运行队列和累计值在重启后按方案初始值恢复，界面显示本次 session，历史运行记录如保存需标注 sessionId。

### 2.3 端口、启动与部署预留

2026-12-23 只读执行 `ss -H -tlnp` 与 `docker ps`。宿主机已有多个项目占用端口，包括 5173、5174、5175、8008、8100、8108、8356、9000、9001、18000、18083、23000、3000、4000、5432、6379 等。UIAgent 规划端口 5188、8188、15088 均无监听，运行前仍必须复核，冲突时失败并输出配置项，禁止杀占用进程或自动漂移端口。已有容器不得停止或修改。

| 用途 | 本机默认 | 配置项 |
| --- | --- | --- |
| Vite 设计工作台 | `127.0.0.1:5188`，strictPort | 开发时使用 UIAGENT_FRONTEND_HOST / UIAGENT_FRONTEND_PORT。Compose 发布时使用 UIAGENT_FRONTEND_PUBLISH_HOST / UIAGENT_FRONTEND_PUBLISH_PORT |
| FastAPI / WS / 帧与生产静态页 | `127.0.0.1:8188` | 发布时使用 UIAGENT_HTTP_PUBLISH_HOST / UIAGENT_HTTP_PUBLISH_PORT。容器内使用 UIAGENT_HTTP_HOST / UIAGENT_HTTP_PORT |
| 样本 TCP Server 的本地覆盖 | `127.0.0.1:15088` | 发布时使用 UIAGENT_TCP_PUBLISH_HOST / UIAGENT_TCP_PUBLISH_PORT。容器内使用 UIAGENT_TCP_BIND_HOST / UIAGENT_TCP_BIND_PORT |

开发时前端代理 `/api/`、`/ws/` 到后端，生产默认由同源反代提供 `frontend/dist`、REST 和 WS。Compose 默认仅向宿主机回环发布端口，分别等价于 `127.0.0.1:5188:80`、`127.0.0.1:8188:8000`、`127.0.0.1:15088:15088`。只有显式设置对应 `*_PUBLISH_HOST` 环境变量才可改为非回环监听。后端存活健康检查统一为 `http://127.0.0.1:8000/api/v1/health`，就绪检查为 `/api/v1/ready`。后续脚本使用已有 uv 和 Python 3.12 建立 `.venv`，使用 `uv sync --frozen`、`npm ci`，开发入口为 uvicorn `uiagent.app:app` 及 Vite。首次锁文件创建在 M1 开发范围完成。

本次无镜像构建与部署。只读镜像核查确认可优先复用 `python:3.12-slim`（ID `313cf8f190a1`）、`node:22-bookworm-slim`（ID `6e6261159fd3`）和 `nginx:1.27-alpine`（ID `6769dc3a703c`）。M4 构建前仍检查构建器和部署环境的架构、标签、Digest 与配置，满足要求时不拉取。更新前记录服务旧镜像 ID，新容器健康检查与冒烟通过后，按第 11 节 SOP 定向删除本次服务被替换且无引用的历史镜像与可确认归属的 `<none>` 镜像。仍被其他容器引用的版本必须保留并记录原因。清理本次构建器闲置缓存后复核镜像与构建缓存占用。

### 2.4 通用安全边界

默认只监听本机回环。Compose 的前端、后端 HTTP 和 TCP 发布绑定均为 `127.0.0.1`。只有管理员显式配置对应 `*_PUBLISH_HOST` 环境变量时才允许非回环监听。跨机部署还必须配置 HTTPS 与登录。Nginx 只反代 `/api/`、`/ws/` 和 `/api/v1/frames/`，所有变更请求校验同源 Origin 和后端会话。运行操作由服务端会话角色控制，设计权限、运行触发权限和参数修改权限分别判断。生成的组件或前端隐藏按钮不构成授权。

不允许模型输出脚本、HTML、模块路径、任意 HTTP 目标或可执行表达式。上传禁止路径穿越、软链接逃逸、压缩炸弹和超大解码图。仅服务端批准的挂载根可读取文件。运行态配置、通信原文、方案名称和图片内容视为不可信输入与潜在敏感数据，按长度截断和脱敏处理。

## 3. `.improject` 解析器与 Scheme Capability Manifest

### 3.1 样本完整结构实测

源样本为 UTF-8 JSON，64,458 字节，根字段只有 `project` 与 `schemaVersion`，版本为数字 6。project.id 为 `27e70622-1d07-4166-b89f-f7576f96d534`。

| 路径 | 数量或字段 | 语义及处理 |
| --- | --- | --- |
| project.cameras | 0 | 原样保留，首版没有相机节点 |
| project.flows | 4 | 每个流程有 UUID、name、nodes、executionConnections、inputSubscriptions、inputPorts、layout、lastAssignedInstanceNumbers |
| flows[].nodes | 51，全部 enabled=true | 字段包括 id、operator、parameters、instanceNumber、firstSourceAttachHandled，24 个节点有 customName |
| nodes[].operator | id、contractVersion | 按二元组选择算子契约，版本不匹配必须诊断 |
| nodes[].parameters | 共 484 项参数包装对象 | 每项为 type 与 value，附录列出参数 key 并集，归档样本保留逐节点原值 |
| executionConnections | 52 | id、sourceNodeId、targetNodeId、exitSide，表示执行先后 |
| inputSubscriptions | 58 | sourceNodeId、sourcePortId、targetNodeId、targetPortId，表示数据依赖 |
| inputPorts | 四个流程均为空 | 保留，首版不推断虚构流程输入 |
| layout | 51 项 | nodeId、x、y，是算子图布局，不直接用作 HMI 网格 |
| lastAssignedInstanceNumbers | 各流程 27/25/29/7 项 | 历史编号元数据，不能据此增加算子节点 |
| project.dataQueues | 3 | id、name、columns、cacheRows、imageRows、asyncTrigger、triggerFlowIds |
| project.globalVariables | 2 | name、type、initialValue、comment，无源 UUID |
| project.communicationDevices | 1 | id、name、type、address、port、localAddress、localPort、pollIntervalMs |
| project.communicationReceiveEvents | 4 | id、deviceId、name、mode、fields、separator、rules |
| project.communicationSendEvents | 4 | id、deviceId、name、mode、items、separator，必须保留，不能遗漏 |
| project.communicationTriggers | 4 | id、name、kind、eventId、command、targetId、priority、matchMode、matchText、action、parameter |

| 流程 | UUID | 节点 | 执行边 | 数据订阅 |
| --- | --- | --- | --- | --- |
| 焊接面 | cd8075e5-21fc-4635-aaf3-c06c3945e29e | 10 | 9 | 11 |
| 皇冠面 | 0aeb453e-6053-4fff-8b74-ec3a530f2eed | 10 | 9 | 11 |
| 外圆面 | f09e7230-4b28-4fa4-aab9-9eabf56c92b2 | 10 | 9 | 11 |
| 三工位_结果汇总输出 | a2af2ec4-d67b-4c22-8b43-8ed58d1bdd35 | 21 | 25 | 25 |

完整节点 UUID、参数包装类型、原始值、执行边和订阅见附录 A。解析器不可把数据订阅缩减为执行边。汇总的 `累计产品OK` 同时依赖历史 OK 与本次总判定，图调度必须等待两个输入。

### 3.2 保真解析与身份规范

1. 导入先限制为 10 MiB JSON、深度 64，拒绝重复 JSON key、NaN/Infinity、非对象根、不支持的 schemaVersion。保存源字节和只读原始 JSON 树，另外构建规范化执行模型。
2. project、flow、node、device、receive/send event、trigger 以源 UUID 为唯一内部主键，拒绝重复或非法 UUID。名称仅用于显示。两个 `外圆面-文本-直接输出` 实际为发送事件重名，其 UUID 分别为 `823a1cd1-0205-49b0-b597-1f8192043fac` 与 `bfba6808-61e6-4574-a8a0-19adc22429fe`，禁止以名称覆盖。
3. 队列源 ID 为 `dq-weld`、`dq-crown`、`dq-outer`，全局变量没有 id。为这些对象建立稳定内部 UUID，约定 `uuid5(projectUUID, kind + "/" + sourceIdOrName)`。Manifest 同时保存 `uuid`、`sourceId`、`name`、`sourcePointer`。内部引用全部使用 UUID，导出仍写回源格式。
4. 源文件的 `data_queue` 使用名称，`communicationTriggers.targetId` 使用流程名称，global-variable 使用变量名称。导入时在对应类型内唯一解析并冻结为 UUID。重名无法消歧即产生阻断诊断，禁止取第一个匹配。事件、流程、节点分别建索引。
   四个源事件都可能显示为“事件触发”，Manifest 和前端必须使用四个消歧标签，格式为 `事件触发 · {receiveEvent.name} → {targetFlowNames.join("、")}`，必要时追加事件 UUID 短后缀。标签只用于显示，路由仍使用 UUID。
5. trigger.targetId 为空时，约定只展开三个图像源工位流程，排除被 dataQueues.triggerFlowIds 指向的汇总流程。该展开写入 Manifest，不能简单运行全部四个流程。
6. type 值包括 `string`、`boolean`、`unsignedInteger`、`floatingPoint`。整数常以字符串保存。规范化解析严格按声明转换，拒绝 bool 当整数、负 unsigned、非有限小数，保留原始包装类型和值。默认值来自契约，已有值来自方案，两者分别展示。
7. 未知字段保留，包括布局、历史编号、编辑器标记、装饰参数及将来扩展。导出仅覆盖批准参数的 value，保持原 type，原字符串数值继续写字符串。未修改时可返回原字节，修改时使用 UTF-8 JSON 重新序列化，要求未知字段结构与值完全一致，无字节同一性承诺。

### 3.3 三层端口发现

- 第一层为 Operator Registry 中 `(operatorId, contractVersion)` 的输入输出契约，定义值类型、可空性、单位、用途和动态端口规则。
- 第二层遍历全部 inputSubscriptions 反推实际被引用的端口，附 `discovery=subscription`。已知端口用强类型，未知端口先标 unknown 与待证实，不能将输入端口当作输出。`receive-data.outputs` 另解析出 out0/out1 等动态输出。
- 第三层收集真实执行结果的字段及类型，附 `discovery=runtime` 和 `observedAtRevision`。只允许增补实际存在、可序列化且符合安全上限的字段，不能在运行时提升写权限。运行值与契约冲突时隔离结果、记录错误，不无声改变绑定类型。
- 同一 UUID+portId 去重，以契约约束为准，保留全部发现来源。图像端口允许显式派生绑定到 frameId/imageUrl，region_count 为非负整数，ok_ng/result 为布尔。UIAgent 只接收支持且类型已确认的可绑定字段。
- 样本的 connected-components.image → select-shape.regions 是显式历史适配点，按 4.3 的 mask+RegionSet 适配，禁止通过任意类型自动转换推广到所有端口。
- 第二个历史适配点是样本 `condition-check.ok_ng` 的 `boolean` → `format-text.text1`。白名单只对这条接线开放 `string | boolean`，boolean 在没有 `%d` 或 `%f` 数值格式说明符时规范化为小写字符串 `"true"` 或 `"false"`。带 `%d` 或 `%f` 的占位符仍必须收到相应 integer/number，禁止把 boolean 隐式当作 0 或 1。其他 boolean→string 接线继续按类型错误处理。

### 3.4 Manifest 契约

Manifest schemaVersion 固定 `1.0`，每次参数或运行字段能力变化增加 manifestRevision。JSON Pointer 遵循 RFC 6901，UUID 均小写标准字符串。以下是规范化结构定义，`[]` 表示数组，`?` 表示可选字段，所有对象默认拒绝未声明字段。原始未知字段只在原始树保存。

```typescript
type ValueType = "integer" | "number" | "boolean" | "string" |
  "image" | "regions" | "overlay" | "object" | "array" | "unknown";
type Identity = {
  uuid: string; sourceId: string; name: string; sourcePointer: string;
};
type PortSpec = {
  portId: string; valueType: ValueType; required: boolean;
  nullable: boolean; readable: boolean; unit?: string;
  discovery: ("contract" | "subscription" | "runtime")[];
};
type ParameterSpec = {
  key: string; label: string;
  type: "integer" | "number" | "boolean" | "string";
  rawType: "unsignedInteger" | "floatingPoint" | "boolean" | "string";
  default: string | number | boolean; current: string | number | boolean;
  enum?: (string | number | boolean)[];
  minimum?: number; maximum?: number; step?: number;
  maxLength?: number; pattern?: string; unit?: string;
  writable: boolean; previewable: boolean;
  applies: "next-run" | "idle-only"; sourcePointer: string;
};
type CapabilityManifest = {
  schemaVersion: "1.0"; schemeId: string; sourceSchemaVersion: 6;
  sourceSha256: string; schemeRevision: number; manifestRevision: number;
  flows: (Identity & {nodeIds: string[]; triggerable: boolean;
    role: "station" | "aggregate"; requiredQueueUuids: string[]})[];
  nodes: (Identity & {flowId: string; operatorId: string;
    contractVersion: number; supported: boolean; enabled: boolean;
    inputPorts: PortSpec[]; outputPorts: PortSpec[];
    parameters: ParameterSpec[]})[];
  queues: (Identity & {cacheRows: number; imageRows: number;
    columns: {name: string; type: ValueType}[];
    asyncTrigger: boolean; triggerFlowIds: string[]})[];
  globalVariables: (Identity & {valueType: ValueType;
    initialValue: string | number | boolean; resettable: boolean})[];
  communicationDevices: (Identity & {type: "tcp-server";
    configuredPort: number; bindOverrideRequired: boolean})[];
  receiveEvents: (Identity & {deviceId: string; triggerIds: string[]})[];
  sendEvents: (Identity & {deviceId: string})[];
  triggers: (Identity & {eventId: string; targetFlowIds: string[];
    priority: number; command: "run-flow"})[];
  diagnostics: {code: string; severity: "warning" | "error";
    sourcePointer: string; message: string}[];
};
```

注册元数据同时生成 Python Pydantic、JSON Schema 与 TypeScript 类型，CI 检查生成物一致。每项参数 default 必须有值，current 缺失则取 default 并记录诊断，控件范围不得比契约范围更宽。字段引用使用 UUID+portId 或 UUID+parameterKey，不能拼接显示名称。

## 4. Python + OpenCV 真实视觉执行引擎

### 4.1 调度、状态机与异常隔离

依赖图取 executionConnections 与 inputSubscriptions 源目标边的并集，去重后 Kahn 拓扑排序。校验同流程端点、无环、必需输入完整、单输入不多源、无悬空 UUID。节点只在执行前驱完成且数据输入全部可用时执行一次，使用每次 run 独立 ResultStore，禁止读取上次 run 的残留输出。

| 状态 | 允许操作与迁移 |
| --- | --- |
| Idle | trigger 建立 run 转 Running，step 建立游标转 SingleStep，参数可更新 |
| Running | 当前流程拒绝重入或入有界触发队列，完成转 Idle，致命流程错误转 Error，stop 请求在安全点结束 |
| SingleStep | 每次 step 执行拓扑顺序中一个就绪节点，保持游标，最后一个节点完成转 Idle，resume 转 Running，stop 释放游标 |
| Error | 保存 run 与节点诊断，reset-error 清除状态后转 Idle，禁止自动重试副作用节点 |

state 是每流程状态，引擎状态为派生视图，任一流程 Running 优先显示 Running，否则 SingleStep、Error、Idle。控制接口必须携带 flowId，all 作用域的 stop 同时终止全部游标并增加运行 epoch。停机后未完成汇总预留按 4.5 回退或隔离。

每流程一把 async lock，三个工位可并发，汇总仅一个消费者。每流程待执行触发上限 32，全局请求上限 128，超限返回 429 或 TCP BUSY，不静默丢弃。每个 run 固定 schemeRevision、parameterRevision、statsEpoch、sourceFrameId、triggerOrigin 和可选 cycleId。节点默认超时 10 秒，流程 60 秒，可配置。线程池超时不能安全杀死计算线程，超时 run 的迟到结果必须按 epoch 丢弃，等待后台任务释放资源，禁止立即无限启动替代计算。

单节点失败停止本 run 的后继并发布 node.error，其他流程可继续。解析错误、参数错误、图像解码错误、队列等待、TCP 不连通分别分类。TCP 无客户端默认产生通信 warning，视觉结果、入队和统计仍成功。预览 run 禁用 TCP 发送、队列入队、全局变量写回和生产统计，避免调参改变计数。

预览与产线执行严格分离。`POST /schemes/{schemeId}/flows/{flowId}/preview` 读取只读方案快照并接受临时 `parameterOverrides` 与可选 `assetId`，返回 `202 Accepted`，响应包含 `previewRunId`、`previewSessionId` 和 `schemeRevision`，不创建 parameter revision。完整预览图像与节点结果通过带 `preview:true` 的事件推送至该设计会话的 `/previewSessions/{sessionId}`。预览拥有独立 `previewRun` 上下文和独立锁，只读复制 flow async lock 的快照，不抢占产线触发的 flow lock，绝不覆盖产线 DataModel、统计、队列或 image cursor。若没有上次原始帧且未传 `assetId`，服务端按当前 flow 的 PathMapper 映射源首帧自然排序后使用，若映射源为空则使用确定性合成图并返回 `source:"synthetic"`，若 fallback=off 则返回 `PREVIEW_ASSET_REQUIRED`，不猜测历史帧。预览结束释放自己的缓存和锁。

Operator 接口为 `execute(inputs, parameters, RunContext) -> OperatorResult`，结果含 typed outputs、frames、overlays、metrics、diagnostics 与待提交 effects。调度器集中提交 effects，算子不得直接跨过会话授权访问任意 socket 或文件。Registry 只注册内置受信实现，不加载上传文件指定的 Python 模块。

### 4.2 公共值类型与几何约定

- ImageValue 包含 frameId、width、height、channels、dtype=`uint8|uint16`、colorSpace=`GRAY|BGR|BGRA`、source=`upload|mount|synthetic` 与进程内 ndarray。JSON 仅投影 FrameDescriptor，禁止序列化 ndarray。
- RegionSet 包含 width、height、connectivity、regions 与进程内 labelMap。Region 为 labelId、area（前景像素数）、bbox `{x,y,w,h}`、centroid `{x,y}`、contours（像素坐标点列）和可计算的 rotatedRect `{center:{x,y},size:{w,h},angleDeg,points}`。bbox 左上包含、右下不包含，坐标原点为原图左上，x 向右、y 向下。
- area 统一为 connectedComponentsWithStats 的像素面积，不能以 contourArea 替代。质心与旋转框可为小数。旋转矩形输出角度按长边归一化为 [0,180)，同时输出四角，前端优先使用四角绘制，消除 OpenCV 版本角度差异。
- Overlay 的后端 Pydantic、共享 JSON Schema 和前端 Zod 使用同一扁平判别 union，定义如下。共用字段为必需项，`regionId` 与 `fill` 可选，`text` 仅在 `kind="text"` 分支必需。

```json
{
  "$defs": {
    "Point": {"type":"object","additionalProperties":false,"required":["x","y"],"properties":{"x":{"type":"number"},"y":{"type":"number"}}},
    "OverlayBase": {
      "type":"object",
      "required":["id","kind","geometry","stroke","opacity","lineWidth"],
      "properties": {
        "id":{"type":"string","minLength":1,"maxLength":128},
        "regionId":{"type":"string","minLength":1},
        "kind":{"type":"string"},
        "geometry":{"type":"object"},
        "stroke":{"type":"string","pattern":"^#[0-9A-Fa-f]{6}$"},
        "fill":{"type":"string","pattern":"^#[0-9A-Fa-f]{6}$"},
        "opacity":{"type":"number","minimum":0,"maximum":1},
        "lineWidth":{"type":"number","minimum":1,"maximum":16},
        "text":{"type":"string","maxLength":8192}
      }
    },
    "Overlay": {
      "oneOf":[
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry"],"properties":{"kind":{"const":"rect"},"geometry":{"type":"object","additionalProperties":false,"required":["x","y","w","h"],"properties":{"x":{"type":"number"},"y":{"type":"number"},"w":{"type":"number","exclusiveMinimum":0},"h":{"type":"number","exclusiveMinimum":0}}}}}]},
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry"],"properties":{"kind":{"const":"point"},"geometry":{"type":"object","additionalProperties":false,"required":["x","y"],"properties":{"x":{"type":"number"},"y":{"type":"number"}}}}}]},
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry"],"properties":{"kind":{"const":"circle"},"geometry":{"type":"object","additionalProperties":false,"required":["cx","cy","r"],"properties":{"cx":{"type":"number"},"cy":{"type":"number"},"r":{"type":"number","exclusiveMinimum":0}}}}}]},
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry"],"properties":{"kind":{"const":"ellipse"},"geometry":{"type":"object","additionalProperties":false,"required":["cx","cy","rx","ry","angleDeg"],"properties":{"cx":{"type":"number"},"cy":{"type":"number"},"rx":{"type":"number","exclusiveMinimum":0},"ry":{"type":"number","exclusiveMinimum":0},"angleDeg":{"type":"number"}}}}}]},
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry","text"],"properties":{"kind":{"const":"text"},"geometry":{"type":"object","additionalProperties":false,"required":["x","y"],"properties":{"x":{"type":"number"},"y":{"type":"number"}}}}}]},
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry"],"properties":{"kind":{"const":"polygon"},"geometry":{"type":"object","additionalProperties":false,"required":["points"],"properties":{"points":{"type":"array","minItems":3,"maxItems":4096,"items":{"$ref":"#/$defs/Point"}}}}}}]},
        {"allOf":[{"$ref":"#/$defs/OverlayBase"},{"type":"object","required":["kind","geometry"],"properties":{"kind":{"const":"polyline"},"geometry":{"type":"object","additionalProperties":false,"required":["points"],"properties":{"points":{"type":"array","minItems":2,"maxItems":4096,"items":{"$ref":"#/$defs/Point"}}}}}}]}
      ],
      "unevaluatedProperties":false
    }
  }
}
```

`oneOf` 位于 Overlay 对象顶层，七个分支分别以 `kind.const` 判别并绑定对应 geometry，因此即使 point 与 text 的几何形状相同也只有一个分支可匹配。`text` kind 必须有 text，polygon 至少 3 点，polyline 至少 2 点。共用字段经 `$defs/OverlayBase` 复用，Draft 2020-12 的 `unevaluatedProperties:false` 拒绝额外字段。CI 使用共享 `schemas/vision/overlay.fixture.json` 逐条校验后端 Pydantic 和前端 Zod，比较接受/拒绝结果与错误路径。图像宽高和 frameId 与 overlays 同一提交。
- 运行浮点值必须有限。绑定前的大对象截断使用完整计数与 truncated 标志，不能把缺失值变成 0、false 或空队列结果。

### 4.3 十四类算子精确规范

#### 4.3.1 `indusmind.image-load`，contractVersion=3，3 个实例

输入无必需端口，输出 `image:ImageValue`，并派生 frameId、filename、source。参数 source_mode 默认 image_folder，允许 image_folder / image_file，source_path 默认空字符串，source_loop 默认 true。路径只经批准的 PathMapper 解析。目录按规范化相对文件名自然排序，支持 png/jpg/jpeg/bmp/tif/tiff。source_loop=false 在尾帧后返回 SOURCE_EXHAUSTED 并停止本次请求，不能无限复用最后一张。图像集替换或参数修订变化时按明确 cursor reset 策略重置读取索引。缺图时按 4.7 的显式 fallback 策略处理，解码失败的真实图不能静默改成合成图。

#### 4.3.2 `indusmind.to-gray`，contractVersion=1，3 个实例

输入 image，输出 image。无参数。BGR/BGRA 使用对应 cvtColor 转灰，单通道原样复制或只读共享。uint16 保留深度，拒绝 float、非有限值与不支持通道数。禁止逐图 min-max 拉伸，避免阈值语义随图片变化。

#### 4.3.3 `indusmind.binarization`，contractVersion=2，3 个实例

输入单通道 image，输出 image，二值 mask 为 uint8 的 0/255，并输出 `threshold_used:number`、`threshold_scale:string`。参数 method 默认 otsu，枚举 fixed / otsu / adaptive_mean / adaptive_gaussian，threshold 默认 128、范围 0..65535，invert 默认 false，block_size 默认 11、奇数 3..255，offset 默认 2、范围 -255..255。

固定阈值采用以下确定性兼容规则，不按当前帧最大值推测位深。

| 输入 dtype | threshold ≤255 | threshold >255 |
| --- | --- | --- |
| uint8 | 使用原 8-bit 数值 | 视作旧 16-bit 标度，`round_half_up(t * 255 / 65535)` |
| uint16 | 视作 8-bit 标度，`round_half_up(t * 65535 / 255)` | 使用原 16-bit 数值 |

因此 uint8 输入下 32767→127、32440→126、128→128。比较采用 `pixel > threshold` 为白，invert 取反。首版导入的三个实例均 `method=otsu`，上述 threshold 值只保留和显示，Otsu 不使用它作固定阈值。Otsu 按 dtype 使用 OpenCV 支持的 uint8/uint16 单通道全局阈值，最后统一转为 0/255 mask，发布实际 threshold_used 与原 dtype。恒定全黑图须得到空前景。

adaptive 两种方法的工作输入固定为 uint8，uint16 先按 65535→255 的线性标度转换，block_size 与 offset 均为该 8-bit 域参数。界面根据 method 禁用无效控件。Otsu 下调整 threshold 会保存新值并提示当前方法不使用此参数，避免用户误认为调参已改变判定。

阈值跨位深规则为本工程兼容约定，尚无原视觉引擎输出可证明逐像素一致。边界测试覆盖 255/256、0/65535、32767/32440/128、反色与 Otsu，禁止在不同算子里各自定义不同缩放。

#### 4.3.4 `indusmind.connected-components`，contractVersion=2，3 个实例

输入 image 为二值或非零前景 mask。参数 connectivity 默认 8、枚举 4/8，keep 默认 all、枚举 all/largest，min_area 默认 0，max_area 默认 4294967295，均为非负整数且 min≤max。调用 connectedComponentsWithStats，排除背景 label 0，以闭区间 min_area≤area≤max_area 先过滤，再按 keep 选择。largest 面积相同时取 labelId 小者。

输出 `regions:RegionSet`、`image:ImageValue`（过滤后 0/255 mask，附内部 RegionSet 关联）及 `region_count:integer`。样本实际订阅 image→regions，适配器优先取该 ImageValue 附带 RegionSet。仅有普通 mask 时，select-shape 依自己的 connectivity 重新分区。RegionSet 必须保持同一原图尺寸，不能把 JPEG 渲染预览作为下游 mask。

样本焊接面面积范围 45000..50000，皇冠面 150000..250000，外圆面 0..4294967295 且 keep=largest。空 mask 输出空 RegionSet、全零 image 和 count=0，属于成功结果。

#### 4.3.5 `indusmind.select-shape`，contractVersion=2，3 个实例

输入 regions 接受 RegionSet 或上述显式 mask 适配，输出 `selected_regions:RegionSet`、`region_count:integer`。参数 feature 默认 area，首版仅允许 area，min 默认 0、max 默认 1e12、闭区间且 min≤max，connectivity 默认 8、枚举 4/8，color_seed 默认 0、范围 0..4294967295。seed 仅影响显示色，不影响区域选择。

已有 RegionSet 直接按 area 筛选，不再次改变 connectivity 或重新量化面积。样本焊接面 min=40000，另外两面 min=0，三个 max 均 1e12。筛选后保留原 labelId，空结果合法。

#### 4.3.6 `indusmind.region-display`，contractVersion=1，3 个实例

输入 image 与 regions，输出 `image:ImageValue`（栅格叠加预览）、`overlays:Overlay[]`、`region_count:integer` 与 `regions:RegionSet`。使用原图不可变副本绘制，灰度转 BGR 仅在显示副本完成。count 为输入区域数，即使隐藏全部图形也不改变计数。

支持 draw_bounding_rect / draw_centroid / draw_contour / draw_convex_hull / draw_fit_ellipse / draw_min_circle / draw_rotated_rect，默认全 false，样本启用质心与旋转矩形。所有选项都有等价矢量 Overlay。椭圆点数少于 5 时跳过该形状并给 warning，其余输出继续。退化区域不能导致除零或崩溃。

feature 默认 area 且首版仅 area，text_anchor 默认 centroid、枚举 centroid/absolute，text_color 默认 `0,255,0`，font_size 默认 16、范围 6..512，opacity 默认 1，text_x/y 默认 0、范围 -100000..100000。栅格绘图与矢量标注使用相同颜色、几何和透明度。前端默认显示原始图 + vectors，可切换栅格图，禁止同时叠加两次。

#### 4.3.7 `indusmind.condition-check`，contractVersion=3，3 个实例

输入动态 integerN / floatN，输出 `ok_ng:boolean`、`result:boolean` 与 `condition_results:boolean[]`。conditions 默认 `integer1,0,0\n`，最大 64 行、每行 256 字符。按真实换行分行，去空行，CSV 每非空行严格为 `portId,min,max`，portId 只允许已订阅的数值输入名，min/max 为有限数值且 min≤max。每行采用包含端点的范围判断，多行由 mode=all/any 合并，默认 all。空有效条件、缺失端口或多余字段均报错。

样本 `"integer1,0,0\n"` 精确表示 region_count 等于 0 时 true，有一个区域即 false。它不是三段 Python 表达式。true 在页面可显示 OK，参与 format-text 的文本仍为小写 `true`。范围三元组语义为本工程明确约定，需在获得原引擎规格或金样时核实，不能声称已证明原软件等价。

装饰参数 font_size、ng_color、ok_color、opacity、result_text、text_x/y 仅影响输出显示元数据，不影响布尔值，通用默认与范围见 4.4。

#### 4.3.8 `indusmind.format-text`，contractVersion=1，4 个实例

输入动态 textN / integerN / floatN / boolN，输出 `text:string`。items 默认 `<text1>`，上限 8192 字符。使用有限状态扫描器识别 `<text1>`、`<integer1>`、`<integer1(%0d)>`、`<float1(%1.2f)>`。数值格式只接受受限 printf 的 d/f，width 0..32、precision 0..12，禁止任意 Python format 属性访问、%n 及过大宽度。缺失引用、格式类型不匹配、未闭合标记必须报错。布尔转字符串统一 true/false，不能替换为 OK/NG。

样本 `format-text.items` 在 JSON 解码后末尾 4 个码位精确为 `0x5c 0x72 0x5c 0x6e`，即两个两字符序列 `\\r`、`\\n`，不是三字符规则。扫描器按单趟有限转义从左到右处理 `\\r`→CR、`\\n`→LF、`\\t`→TAB、`\\\\`→单个反斜杠，其余反斜杠保留字面量。禁止用 `unicode_escape` 处理整段中文。样本 `send-data.end_info` 在 JSON 解码后已经是真实 CRLF，码位为 `0x0d 0x0a`，无需二次反转义。格式化结果若已经以同一 CRLF 结束，send-data 不得再拼第二个 CRLF，采用后缀检测防重复。`<integer1(%0d)>` 取十进制整数，`<float1(%1.2f)>` 保留两位小数并使用小数点。输出最大 64 KiB。

历史白名单适配允许 `condition-check.ok_ng:boolean` 接入 `format-text.text1`，只有无数值说明符时转为小写 `true`/`false`。受限 printf 文法为 `%(0)?([0-9]{1,2})?(\\.[0-9]{1,2})?[df]`，因此显式允许 `%0d`，并依说明符严格检查 integer/number 类型。boolean 遇 `%d` 或 `%f` 直接返回 TYPE_MISMATCH，禁止隐式数值化。

separator 默认 `;`，仅用于多个 items 条目的分隔解析。element_separator 默认 `,`，用于数组元素拼接，array_separator 默认 `0`，是历史“无额外数组分隔”枚举值，首版接受 0/1，1 使用换行。end_type 默认 none，枚举 none/cr/lf/crlf，只在末尾尚无所需后缀时补齐。hex_output 默认 false，true 生成 UTF-8 字节的空格分隔大写十六进制文本。样本均为标量、array_separator=0、end_type=none、hex_output=false。装饰字段不改变正文。

样本焊接面 count=0 输出 `焊接面结果:true,缺陷区域个数:0` 加 CRLF。汇总格式输出 `产品总计:总数=1,NG=0,OK=1,总合格率=100.00%`，TCP 发送层按需补一次 CRLF。

#### 4.3.9 `indusmind.string-compare`，contractVersion=1，3 个实例

输入动态 inputN:string，输出 `result:boolean`。expected 默认空字符串，最大 8192 字符，ignore_case 默认 true，mode 默认 all-equal，首版枚举 all-equal / any-equal。对每个实际已订阅输入与 expected 做全字符串相等比较，ignore_case 使用 casefold。无输入报错，不自行采用 contains、不 trim 正文。

样本 expected 为 `焊接面结果:true`、`皇冠面结果:true`、`外圆面结果:true`。队列保存的完整行先由 receive-data 按逗号分列，`out0#0` 取首段，所以能够精确相等。若误将整段 `...,缺陷区域个数:0` 直接输入，本算子应返回 false，测试必须捕获这一错误路径。

#### 4.3.10 `indusmind.logic-operation`，contractVersion=2，1 个实例

输入 operandN:boolean，输出 result:boolean。operation 默认 and，枚举 and / or / xor / not，not 必须恰好一个输入，其他至少两个输入。xor 按 true 个数奇偶定义。字符串 `"false"` 不能用 Python truthiness 变成 true，只接受已类型化 bool。样本以三工位结果的逻辑与生成整件总判定。

#### 4.3.11 `indusmind.value-convert`，contractVersion=1，5 个实例

输入 in_text/in_int/in_float/in_bool，恰好一个有效已订阅输入。输出依目标为 out_string / out_int / out_float / out_bool，契约可发现全部端口，未选择输出标记本 run unavailable。target_type 默认 string，枚举 string / int / float / bool，decimals 默认 6、范围 0..12，hex_prefix 默认 false。

字符串整数只接受完整十进制数字含可选符号，float 转 int 向零截断，bool 转 int 为 0/1。bool 字符串只接受不区分大小写的 true/false/1/0，不能把非空文本都当 true。float 必须有限，整数范围限定有符号 64 位，越界报错。浮点转字符串按 decimals 保留位数，整数转字符串不加小数，bool 转字符串为 true/false。hex_prefix=true 仅 int→string 时使用 `0x` 十六进制，其余组合报参数错误。

#### 4.3.12 `indusmind.variable-calculation`，contractVersion=1，4 个实例

输入 integerN/floatN/boolN，输出由 output_type=int/float/bool 选择 out_int/out_float/out_bool，默认 int。expression 默认 `<integer1>`，最大 4096 字符。以 token 级替换将 `<integerN>` 等映射为局部变量，将函数 token `if(` 解析为专用 If 节点或重写为内部 iff 名称后用 `ast.parse(mode="eval")`。

常量仅允许 `int|float|bool`，禁止 bool 参与任何算术运算，禁止字符串常量。解释器仅允许获准 Name、二元 + - * /、一元 +/-、比较 == != < <= > >= 与惰性 if(cond,a,b)。AST 节点上限 256、深度 32，拒绝 Attribute、Subscript、lambda、容器推导、导入、任意 Call、幂和字符串运算。**严禁 eval、exec、compile 后执行以及 NumPy/Python 表达式求值捷径。** 每个中间结果必须通过有符号 64 位整数边界或 `math.isfinite` 校验，乘法和除法在执行前后均做检查，超界返回 `CALCULATION_OVERFLOW`，防止大整数连乘 DoS。if 只求选中分支，避免分母为零时执行未选分支，其他除零返回 `CALCULATION_ERROR`。

`output_type=int` 只接受整数结果并保持有符号 64 位，`output_type=float` 允许 int→float 提升但必须有限，`output_type=bool` 只接受比较或布尔结果，禁止数字 truthiness。float→int 不自动截断，只有显式的 `value-convert` 才按向零截断规则执行。每步的类型检查先于写回。

name 是输出显示名称，默认空，不因与全局变量同名自动写回。initialize 默认 false，initial_value 默认 `0`，initialize=true 只在引擎 session 初始化时建立算子本地初值，不能每次执行把累计归零。真正写回由 send-data 的 effect 完成。

样本四式精确为 `<integer1> + 1`、`<integer1> + <integer2>`、`<integer1> - <integer2>`、`if(<integer1> > 0, <integer2> * 100 / <integer1>, 0)`。ProductNG 与 ProductRate 为派生值，不是 globalVariables 中新增的持久变量。

#### 4.3.13 `indusmind.receive-data`，contractVersion=5，4 个实例

输入无必需端口，从运行上下文读取，输出由 outputs 定义的动态 outN:string。source 默认 data-queue，枚举 communication-device / data-queue / global-variable。row_num 默认 1、范围 1..256，outputs 默认 `out0#0`，key 默认空，split_info 默认 `,`，communication_device / data_queue / global_variable 默认空。

- data-queue 模式只读当前汇总事务已预留的行，普通显式读取需要通过协调器原子预留，不能无锁 popleft。样本以及首版契约只支持队列单列 `columns[0]`，多列队列在导入诊断阶段阻断对应流程，不猜测列名。样本 row_num=1，先从 `columns[0]` 取得完整字符串，去掉一个协议末尾 CRLF，再按 split_info 切分，`out0#0` 将第 0 段映射到 out0。outputs 用 `;` 分隔映射项，重复输出名、缺列或越界报错，不返回空字符串冒充 OK。
- `key` 是 legacy selector。非空时必须是 outputs 已声明的 outN 之一，样本 `key=out0` 且只有 out0 映射。它不能覆盖列或行来源，不能将同名 global variable 误解释为队列 key。
- global-variable 模式中 `out0#ProductTotal;out1#ProductOK` 对同一 statsEpoch 的一致快照读取两个命名变量，转规范字符串输出。空 global_variable 不影响显式 outputs 名称映射。禁止把变量字符串送入表达式执行。
- communication-device 模式从匹配接收事件的不可变 payload 读取字段，设备 UUID 必须匹配本次 triggerOrigin，可用 outputs 将字段名映射到 outN。不消费全局“最后一次 TCP 消息”。
- row_num>1 的约定输出为同一列/字段各行用 LF 拼接的文本，空队列等待不能占用调度锁。首版样本的汇总始终 row_num=1。无法支持的字段编码或模式必须在导入诊断中阻断对应流程。

#### 4.3.14 `indusmind.send-data`，contractVersion=4，9 个实例

输入 SendDataN，输出 `sent:boolean`、`text:string` 和可选 bytes_count。output_type 默认 communication-device，枚举 communication-device / data-queue / global-variable。映射语法为 `destination#SendDataN`，多个映射用 `;` 分开，禁止重复目的字段与悬空输入。初始 mapping 默认空，单一输入可按模式使用其默认目的字段。

- communication-device 仅使用 communication_device 指定 UUID，忽略其他模式遗留 data_queue 值。样本 `queue0#SendData1` 与 `Address#SendData1` 都为直接输出 payload 的历史目的别名，不能据此真的读队列或远程地址。`send_event_id="0"` 表示未选发送事件，直接输出；不得按发送事件名称或列表位置猜测重名事件。
- data-queue 解析 data_queue 唯一名称为内部 UUID，`结果#SendData1` 按列名入队完整文本，不先丢掉缺陷计数。入队作为单次节点 effect 提交，同一 run+node 不重复入队。
- global-variable 解析 global_variable 唯一名称，按变量声明类型校验输入文本，样本 string `"1"` 写为 int 1，`"1.5"` 不能截断写为 1。两个统计变量写操作由同一汇总事务收集并原子提交。
- end_enable 默认 false，end_info 默认空，split_enable 默认 false，split_info 默认 `,`。多输入 split_enable=true 按 split_info 合并，false 依 mapping 顺序原样拼接。end_info 用同样的有限转义规则解码，末尾已有同一后缀则不重复附加。样本 format-text 已带 CRLF，通信发送必须只有一个 CRLF。
- hex_send 默认 false，true 将输入作为严格偶数长度十六进制字节解码发送，允许空格分隔。hex_to_hex_send 默认 false，与 hex_send 组合在首版不支持，非默认值必须阻断，不能静默忽略。通信默认 UTF-8 文本。
- key、send_event_rule 默认空，function_code 默认 4、vision_device_type 默认 0。首版仅支持样本取值，非默认的未实现专有功能返回 UNSUPPORTED_PARAMETER。装饰参数只影响日志显示元数据。

### 4.4 参数元数据、装饰参数与在线调参白名单

本节的范围为首版输入安全上限，非原软件全量能力承诺。源原值超出实现范围时保真存储并产生阻断诊断，不擅自钳制或改写。

通用装饰参数默认值为 font_size=16、ng_color=`255,0,0`、ok_color=`102,255,0`、opacity=1、result_text 空、text_x=0、text_y=0。范围依次为 6..512、3 个 0..255 整数组成的字符串、相同 RGB 规则、0..1、最多 8192 字符、-100000..100000。样本当前值始终优先于默认值。所有未知参数保留但 writable=false。字符串的统一上限 8192，路径上限 4096，枚举、AST 和映射字段另用各节更严格上限。

`ParameterSpec.type` 是规范化类型，`rawType` 只保留 `.improject` 包装类型。`connectivity` 的规范化 `type` 为 `integer`，`rawType="string"` 时保存源字符串 `"4"` 或 `"8"`，校验后内部使用整数，导出按原 `rawType` 无损回写字符串。`array_separator` 的规范化 `type` 为枚举整数 `0|1`，`rawType="string"` 时同样保存 `"0"` 或 `"1"`，禁止回写为 JSON 数字。所有 string-wrapped numeric 参数都按同一规则保存 `rawValue` 与规范化值，不能只凭 UI 控件类型丢失源包装。

| 参数组 | 在线写入策略 | 校验 |
| --- | --- | --- |
| binarization 的 method/threshold/invert/block_size/offset | next-run，可预览 | 类型、枚举、位深口径、奇数 block_size |
| connected-components 的 connectivity/keep/min_area/max_area | next-run，可预览 | 面积有序且为整数 |
| select-shape 的 feature/min/max/connectivity/color_seed | next-run，可预览 | feature 首版仅 area，范围有序 |
| region-display 的所有显示参数、条件/文本算子的通用装饰参数 | next-run，可预览 | RGB、透明度、几何上限 |
| condition-check 的 conditions/mode | next-run，可预览 | 编译范围条件并验证已订阅端口 |
| format-text 的 items/separator/element_separator/array_separator/end_type/hex_output | next-run，可预览 | 完整解析与长度限制 |
| string-compare 的 expected/ignore_case/mode，logic-operation.operation | next-run，可预览 | 枚举及动态输入数 |
| value-convert 的 target_type/decimals/hex_prefix | idle-only | 需重新检查下游端口和现有 Binding Spec 类型，失配拒绝 |
| variable-calculation.expression/output_type/initialize/initial_value/name | 仅设计模式 idle-only | 受限 AST 与下游类型检查，不能由普通 HMI 写入 |
| image-load 的 source_loop | next-run，可预览 | 布尔 |
| image-load 的 source_path/source_mode | 仅受控图片集/挂载设置，idle-only | 资产 ID 与允许根校验，禁止模型写任意路径 |
| receive/send-data 的路由、映射与 I/O 参数 | 仅方案设计配置，idle-only | 引用完整性、模式白名单、TCP 副作用策略 |
| TCP 监听、队列容量、全局变量定义 | 运行设置或重新导入，idle-only | 不暴露为算子参数控件 |

参数 Patch 必须带 expectedSchemeRevision、expectedParameterRevision，类型与白名单均服务端校验。全部合法后一次原子提交，不接受部分成功。运行中的 run 保持快照，新值从下一 run 生效，返回 effectiveAfterRunId。idle-only 项在任何受影响运行或单步游标存在时返回 409。

重置可选择 imported（导入当前方案时的值）或 defaults（契约默认值），必须显式选择，默认 imported。预览使用第 8 节独立的 preview 路由和只读方案快照，不在 PATCH 中复用产线执行锁，不消耗生产图片游标，不发送 TCP、不入队、不写全局、不计统计。导出方案使用保真树应用已提交参数，不写回仅用于本机的 TCP 和路径覆盖。

### 4.5 数据队列、异步齐备触发与统计事务

三条队列的 cacheRows 均 256、imageRows 均 10、asyncTrigger 均 true，columns 均只有 `{name:"结果",type:"string"}`，triggerFlowIds 均指向汇总流程 `a2af2ec4-d67b-4c22-8b43-8ed58d1bdd35`。cacheRows 限制未消费数据行数，imageRows 限制队列持有图像引用的最新行数，不改变文本保留行数。

协调器先从汇总流程内的 receive-data 静态求出 requiredQueueUuids，本样本对应源 `dq-weld`/`dq-crown`/`dq-outer` 的三个稳定 UUID。asyncTrigger 表示入队唤醒一次“齐备检查”，并不表示每一入队立即无条件启动汇总。

1. 入队记录最少为 `{rowId,queueUuid,values,createdAt,flowId,runId,cycleId?,statsEpoch,frameId?}`，其中 values 按列 schema 类型化。行图像引用不改变列值，只保留符合 H5 分层规则的可取帧引用，超出展示帧池时仅淘汰图像引用。三队列共用一次短临界区检查和预留。只有每条至少一行，才原子预留各自队首一行组成 AggregateBatch，并递减可用行数。
2. batch 内保存 immutable 三行、各行 UUID、statsEpoch、batchId，receive-data 只能从该 batch 读取。只有一个汇总消费者，入队通知合并，避免同一组三行被重复执行。
3. 汇总读取历史 ProductTotal/ProductOK 一致快照，计算本次全 OK、total+1、ok+bool、ng=total-ok、rate=ok*100/total，将两项写回与 batch 消费标记在同一内存事务提交。随后发布统计与 TCP 待发送记录。相同 batchId 重试只能读到已提交结果，不能再次累计。
4. 纯计算失败且没有提交时将预留行按原 FIFO 顺序归还一次，并将该 batch 标记 failed 隔离，停止自动汇总重试。操作员明确重试后才解除隔离，防止错误行忙循环。提交后 TCP 失败不回退统计、不重新消费。
5. 每次完成检查是否仍齐备，最多连续处理 32 batch 后让出事件循环，再调度剩余。只有某一队列有多行时保留等待，绝不以空字符串或 false 补齐另外两条。队列入队、统计读写和完成标记均检查 run.statsEpoch，clear 之后任何旧 epoch 的迟到 effect 一律丢弃。
6. 队列满时拒绝该次入队并标记 run 为 QUEUE_FULL，不覆盖最旧未配对数据。运行监控显示深度与最旧等待时长，默认 30 秒出现 stalled warning，超时不自动丢行。
7. Clear statistics 取得汇总协调锁，增加 statsEpoch，将两个变量原子置导入 initialValue，清空旧 epoch 待汇总行与预留，丢弃旧 run 的迟到统计写入。记录清零操作者和清除数量。清零前存在旧 run 时返回其不会计入新 epoch 的明确信息。

原协议没有 productId。本样本默认按每工位 FIFO 第 N 个结果配对，不能保证工位漏触发、手工单触发混用时仍对应同一实物。all,trigger 一次请求给三个工位同一 cycleId，额外写入旁路元数据，但首版 FIFO 契约保持一致，单触发显示配对风险。禁止用 UI 隐藏这个工艺限制，接真实产线前需与所有者确认可用的工件关联字段。

队列与统计首版在内存，重启不恢复未消费行。清零、重启和重新导入方案均产生 session/epoch 事件。TCP 不提供端到端 exactly-once 保证，默认每条发送尝试一次，失败日志可见，由操作员决定重发，重发不得重跑累计事务。

### 4.6 TCP Server、接收规则与触发器

样本通信设备类型 tcp-server，源监听端口 5000，源 localAddress 是其他主机的局域网地址。本机使用 UUID 级运行覆盖映射为 localhost:15088。原 address、localAddress、port、localPort 仍保存在保真树，覆盖在 settings 中单独保存，不直接尝试绑定不属于本机的地址。未配置可用覆盖时启动通信失败给明确诊断，视觉引擎仍可通过 Web 触发。

使用 asyncio.start_server，支持多客户端，默认上限 8、每帧上限 64 KiB、每连接输入速率 50 帧/秒、空闲 300 秒。TCP 是字节流，separator=`,` 是字段分隔符，不是报文边界。样本没有定义报文分帧，首版明确采用 UTF-8+LF 收帧，允许 CRLF 并去掉一个末尾 CR，能够处理粘包、分包和多字节字符跨包。无换行不触发，超长/无效 UTF-8 关闭该连接并记录 warning。其他现场协议通过运行设置明确 framing，禁止靠一次 read 充当一帧。

text-assembly 接收模式按 fields 数组顺序将 separator 分割得到的字段赋给 in1/in2。样本字段 start=0、length=0，约定此组合表示整个对应分段。其他 start/length 组合首版拒绝并诊断 UNSUPPORTED_FIELD_SLICE，后续增加字节/字符口径测试后扩展。rules 全部按 AND，当前支持 equal，逐字段大小写敏感精确比较，字段数不符返回 unmatched，不 trim 业务字段。

| 接收文本（后附 LF 或 CRLF） | receive event UUID | trigger 优先级 | 实际目标 |
| --- | --- | --- | --- |
| weld_surface,trigger | 48e34158-c958-4f31-9404-b73565ea19c5 | 0 | 焊接面 |
| crown_surface,trigger | b3f14faf-1e16-4f2a-ba9a-73afcacb049d | 1 | 皇冠面 |
| outer_surface,trigger | 5e1fc537-c8e5-4909-bbf0-7d0f45d5eb44 | 2 | 外圆面 |
| all,trigger | eadb8b81-4ddd-415b-8540-a9f984907a5a | 3 | 三个工位同时提交，汇总等齐备后自动触发 |

communicationTriggers 按 priority 升序、同优先级按 UUID 排序。kind=event 时只对 eventId 路由，样本空 matchText 不能再次拿来匹配整段文本。command 仅允许 run-flow，空 action/parameter 保留，非空未支持值拒绝。单条报文同一触发 UUID 最多执行一次，但两个独立相同报文属于两个合法请求，不能基于内容去重。

发送层不以名字挑发送事件。Web 触发无来源连接时按设备设置发送给当前已连接客户端，默认广播并逐连接记录结果。TCP 触发产生的工位结果默认回到原连接。汇总若三行来自同一仍存活连接则回该连接，否则按设备的显式广播策略发送，日志注明 mixed-origin。slow client 的有界输出缓冲 256 KiB，超限断开该连接，不能阻塞视觉线程。`writer.drain()` 仅证明本地传输缓冲接受，不证明对端已处理。

通信监控事件包括 deviceId、connectionId、direction、timestamp、eventId、triggerIds、runId、batchId、byteCount、脱敏且截断的 text、outcome 和 errorCode。内存环形日志默认 1000 条，不把 TCP 消息当模型指令，不自动把原文发给网关。

### 4.7 图片映射、上传与确定性合成图

路径映射配置按最长规范化前缀匹配，例如 `H:/SES_Line_8_soft` 到经用户批准的本机挂载根或某个 assetSetId。统一盘符大小写和斜杠后匹配路径边界，拒绝 `..`、UNC、设备路径、NUL 和解析后逃逸允许根的软链接。源方案中的三个目录各自映射到工位图片集，界面显示实际来源。只能列出批准根内的图片，不能通过 API 读取任意绝对路径。

前端支持建立图片集、批量上传、缩略图、工位分配、当前游标与删除。每文件默认 20 MiB，单图解码后上限 16 Mpx、最多 4 通道，单次 100 张、单会话资产 1 GiB。服务端强制配置 `OPENCV_IO_MAX_IMAGE_PIXELS=16777216`，先检查 magic/格式并读取 PNG/JPEG/WebP/BMP/TIFF 头部宽高，超过 16 Mpx 在完整 `cv2.imdecode` 之前立即拒绝。随后才受限解码并再次核对 shape，防止解压炸弹和 OOM。用随机 UUID 文件名存储，原文件名仅元数据。删除正在运行引用的图片集返回 409。

fallback 配置枚举 off / when-missing / synthetic-only，默认 when-missing，未映射或目录为空时才启用，目录存在但图片损坏时报错。合成图规则以 seed=20261223、工位 UUID、sampleIndex 和 variant 生成固定像素，使用 1024×1024 uint8 灰度或对应 16-bit 标度。算法输入的 OK 金样必须是全图单一恒定灰度值，方差严格为 0。这样外圆面 `min_area=0, keep=largest` 经 Otsu 也稳定产生 `region_count=0`。暗灰定子环只允许在独立装饰预览层绘制，或按经过严格灰阶比例验证的规则只用于 NG 样本，不能混入 OK 算法输入。

OK 金样为全零前景的暗图，可以提供独立装饰预览但算法输入不加亮色标签。NG 金样在暗底加入不接触图边界的亮实心矩形，焊接面 220×220=48400 像素，皇冠面 450×450=202500，外圆面 100×100=10000，并控制背景环低于 Otsu 阈值。M1 必须以实际算子断言各图 region_count 为 0/1、总统计变化和可见轮廓，通过后才称为合成缺陷金样。随机噪声不改变首批固定金样，可另设 robustness 样例。

合成来源提示在每个 VisionImageView 和会话顶部常驻，导出方案不把 synthetic 图路径写进原 Windows 路径。真实图片的金样比较和原引擎等价性另行验收。

## 5. A2UI v1.0 协议适配与工业视觉 Catalog

### 5.1 协议信封和状态同步

使用锁定的 `@a2ui/web_core` `MessageProcessor` 与 `@a2ui/react` `A2uiSurface`。本项目采用多 Catalog 混用模式。surface 默认 `catalogId` 固定为合规 Draft 2020-12 URI `https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json`，`MessageProcessor` 启动时注册该 vision Catalog 和基础 `https://a2ui.org/catalogs/basic/v1/catalog.json` 两个 Catalog。默认 Catalog 的组件可以省略 `@catalogId`。任何引用非默认 basic Catalog 的组件实例都必须显式带 `"@catalogId":"https://a2ui.org/catalogs/basic/v1/catalog.json"`，不能根据组件名称回退解析。前后端验证器均加载同一组本地协议 Schema，组件 Catalog schema 是唯一属性白名单。

动态属性类型写在 Catalog 自身的 `$defs` 叶子定义中。`D<string|number>`、`D<Array<Overlay>>`、`DataBinding` 和 `FunctionCall` 均从 Catalog `$defs` 引用，只有 `common_types.json#/$defs/DataBinding` 与 `common_types.json#/$defs/FunctionCall` 可以跨 Catalog 引用。Catalog 不通过远程 `$ref` 取定义，CI 对解析后的 `$defs` 做无网络校验。

| 操作 | A2UI v1.0 信封 | UIAgent 约束 |
| --- | --- | --- |
| 创建 | `{"version":"1.0","createSurface":{"surfaceId":"…","catalogId":"https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json","components"?:[…],"dataModel"?:{…}}}` | surfaceId 会话内唯一，两个 Catalog 已注册，组件树可随后补发 |
| 组件树增量 | `{"version":"1.0","updateComponents":{"surfaceId":"…","components":[{"id":"root",…},…]}}` | `updateComponents` 只有 upsert 语义，新增或更新消息中的组件，不删除旧组件。引用完整、无孤儿/循环、Catalog 允许类型和父子结构 |
| 数据更新 | `{"version":"1.0","updateDataModel":{"surfaceId":"…","path":"/…","value":…}}` | path 遵循 A2UI v1.0，`/` 更新根，null 明确删除；运行流仅发轻量数据 |
| 删除 | `{"version":"1.0","deleteSurface":{"surfaceId":"…"}}` | 删除版本或切换项目时清理处理器与历史 surface |
| 点击/受控动作 | Renderer→Agent `{"version":"1.0","action":{"name":"…","surfaceId":"…","sourceComponentId":"…","timestamp":"ISO-8601","context":{…}}}` | action 名必须由 Binding Spec 解析为服务端 allowlist command |
| 参数改变 | 同一个 v1.0 action 信封，name=`param.propose`，context 含 bindingId、value、expectedRevision | 前端原生控件通过 DataModel 呈现已接受值；建议值先执行服务端修订校验，不能直接信任 data binding 写入 |
| Agent 函数 | A2UI 标准 `callRendererFunction`、`agentFunctionResponse` 和 renderer-to-agent `callAgentFunction` | 首版不生成任意函数；若使用必须由 Catalog 声明精确 Schema 与白名单实现 |
| 错误 | Renderer-to-Agent v1.0 `error` | 带 schema 路径、surfaceId、code；转为可观察诊断，不隐藏渲染失败 |

A2UI Renderer-to-Agent Schema 没有单列的通用“数据模型编辑”信封。交互输入统一通过标准 action envelope 表达，context 由 A2UI 实际绑定值解析，FastAPI 返回新 revision，再以 updateDataModel 更新受控展示。因此在线参数不会绕过后端鉴权与范围验证。

`removeComponent`、Undo/Redo 产生的拓扑删除、版本回滚和整页重生成都不能只发送 upsert 后留下旧组件。服务端先发送 `deleteSurface`，再用当前 `dataModel` 快照发送 `createSurface` 和完整组件集，或使用新 `surfaceId` 原子创建后切换引用。切换完成才释放旧 surface。这样 `STRICT_VALIDATION` 不会因为孤儿组件而报错，旧 surface 失败时保留旧版本并返回诊断。

### 5.2 Catalog 共通属性规则

Catalog ID 为 `https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json`，协议版本 1.0，与 A2UI 消息信封 `version:"1.0"` 对齐。基础 Catalog ID 为 `https://a2ui.org/catalogs/basic/v1/catalog.json`。A2UI v1.0 DynamicString、DynamicNumber、DynamicBoolean、DynamicValue 使用字面值、`{"@path":"/pointer"}` 或获批的标准 FunctionCall。首版不需要模型生成函数调用。所有动态属性的类型在对应 Catalog `$defs` 中闭合定义，跨 Catalog 只允许引用 `common_types.json` 的 DataBinding 和 FunctionCall。

下面的 Props 表即完整 v1 首版 Schema。除列出键外均 `additionalProperties:false`。`R` 是必需项，`D<T>` 是 A2UI v1 Dynamic<T>。缺省值写入初始组件 Props，不依赖 React 隐式缺省。

业务/API 实体的 `schemeId`、`flowId`、`nodeId`、`bindingId`、`documentId`、`surfaceId` 和 `frameId` 使用 RFC 4122 UUID 字符串。A2UI `ComponentId` 是另一套标识，严格匹配 `^[\p{XID_Start}_][\p{XID_Continue}]*$`，例如 `root` 或 `c_<32位小写hex>`，不能使用连字符，也不能数字开头。`ComponentPatch.targetComponentId`、`BindingSpec.componentId`、`GridLayout.items[].componentId` 和规则生成器创建的所有组件 ID 都使用 ComponentId。服务端 A2UI 校验必须调用 `a2ui-core` 基于 `regex` 包的 ECMA-262/XID 校验器，并对拒绝结果给出 JSON Pointer，禁止直接用标准库 `re` 驱动裸 `jsonschema.Draft202012Validator`。

| 组件 | Props Schema、约束与缺省值 |
| --- | --- |
| `GridLayout` | 不再声明 `children`。`columns: integer` 1..24，默认 12；`rows: integer` 1..64，默认 8；`gap: D<number>` 0..64，默认 12；`items: [{componentId: ComponentId R,x:integer≥0 R,y:integer≥0 R,w:integer 1..24 R,h:integer 1..64 R}]` 是唯一子组件引用，每个可视子 ID 恰一次、范围内不重叠。A2UI 动态模板对象不能放入 items，组件实体必须通过 `componentId` 指向同 surface 的组件。 |
| `VisionImageView` | `frameId:D<string>` R；`imageUrl:D<string>` R；`width:D<number>` R；`height:D<number>` R；`overlays:D<Array<Overlay>>` 默认 `[]`；`fit:"contain"\|"cover"\|"pixel"` 默认 contain；`showSource:D<string>` 默认空；`showFrameMeta:D<boolean>` 默认 true；`alt:D<string>` 默认空。Overlay Schema 使用 4.2 的判别 union，最多 512 项，每次仅一种几何。 |
| `OkNgLamp` | `value:D<boolean>` R；`okLabel:D<string>` 默认 OK；`ngLabel:D<string>` 默认 NG；`unknownLabel:D<string>` 默认待检；`unknown:D<boolean>` 默认 false；`okColor:D<string>` 默认 `#22c55e`；`ngColor:D<string>` 默认 `#ef4444`；`size:"sm"\|"md"\|"lg"` 默认 md。unknown=true 显示中性灰，不推断为 NG。 |
| `KpiMetricTile` | `label:D<string>` R；`value:D<string\|number>` R；`unit:D<string>` 默认空；`precision:integer` 0..6 默认 0；`tone:"neutral"\|"good"\|"warning"\|"bad"` 默认 neutral；`trend:D<number>` 可选；`updatedAt:D<string>` 可选。 |
| `TrendChart` | `title:D<string>` R；`series:D<Array<{name:string,color:string,points:Array<{x:number,y:number}>}>>` R，≤4 组、每组 ≤600 点、有限数值；`xLabel:D<string>` 默认空；`yLabel:D<string>` 默认空；`yMin:D<number>`、`yMax:D<number>` 可选且 min<max；`maxPoints:integer` 1..600 默认 120。 |
| `InspectionTable` | `columns:Array<{key:string,label:string,type:"text"\|"number"\|"status",width?:number}>` R，1..12 个唯一 key；`rows:D<Array<Record<string,string\|number\|boolean\|null>>>` R，最多 500 行；`maxRows:integer` 1..500 默认 100；`emptyText:D<string>` 默认暂无记录；`rowKey:string` R，必须为列或保留字段 `id`。 |
| `CommStatusBadge` | `status:D<"connected"\|"disconnected"\|"listening"\|"error">` R；`deviceName:D<string>` R；`address:D<string>` 默认空；`lastEventAt:D<string>` 可选；`pendingCount:D<number>` 默认 0，≥0；`showAddress:D<boolean>` 默认 false。 |
| `TriggerButton` | `label:D<string>` R；`action:Action` R，事件只允许 trigger.run；`flowIds:Array<string>` R，非空 UUID；`disabled:D<boolean>` 默认 false；`confirm:D<boolean>` 默认 true；`variant:"primary"\|"secondary"\|"danger"` 默认 primary。前端 actions 绑定再次限制对象与 scope。 |
| `ParamControlPanel` | `title:D<string>` 默认参数；`parameters:Array<{bindingId:string,flowId:string,nodeId:string,key:string,label:string,type:"integer"\|"number"\|"boolean"\|"string",value:D<Value>,min?:number,max?:number,step?:number,enum?:Array<Value>,unit?:string,readOnly:boolean}>` R，≤64 项；`onPropose:Action` R，只允许 param.propose；`onReset:Action` 可选，只允许 param.reset；`previewEnabled:D<boolean>` 默认 true。所有范围字段必须匹配后端 Manifest。 |

Overlay 全量 Schema 与 4.2 的共享单一真源完全相同。它是扁平判别 union `{id,regionId?,kind,geometry,stroke,fill?,opacity,lineWidth,text?}`。`kind=polygon|polyline` 时 geometry `{points:[{x,y},…]}`，分别至少 3/2 点，rect 为 `{x,y,w,h}`，point 为 `{x,y}`，circle 为 `{cx,cy,r}`，ellipse 为 `{cx,cy,rx,ry,angleDeg}`，text 为 `{x,y}` 并要求 text。`unevaluatedProperties:false`、`regionId?`、`fill?`、颜色和数量上限均由共享 fixture 决定。Schema 使用 zod 与 `@a2ui/web_core/v1_0` CommonSchemas 组合生成，外部输入须 strict parse。CSS 不接受字符串 URL、表达式或任意 HTML。

### 5.3 高频图像、DataModel 与 Binding Spec

图像通过受会话鉴权保护的 `GET /api/v1/frames/{frameId}` 读取二进制 JPEG/WebP 预览，源图保持原始 dtype 在后端，明确返回固定质量与缩放分辨率。浏览器以 HTTP 缓存 5 秒和 ETag 复用，Nginx 必须透传 `If-None-Match`，帧 URL 含不透明 frameId。缓存分两层。每工位固定钉住最近 1 帧原始源图，专供预览复用，不因展示淘汰。展示/队列引用帧池容量至少为 `max(imageRows + 2, 12)`，默认 12，单帧 16 MiB，总量 256 MiB，先淘汰最老且无 run 引用的帧。中间算子帧只在 `SingleStep` 模式短留，不能占用源图钉住槽。淘汰后 410 FRAME_EVICTED。预览裁剪与矢量坐标用原始帧坐标，不将 overlay 烘焙进源图。

`VisionImageView` 用 `(frameSeq, frameId)` 作为单调提交键。收到更大的 frameSeq 时用 `AbortController` 取消旧的图片请求，较小 frameSeq 或相同 frameSeq 的不同 frameId 不能覆盖当前提交。位图解码完成后只放入同 frameId 的待提交槽，必须同时拿到该 frameId 的 overlays、width、height 和 DataModel revision，才以一次原子双缓冲切换图像与叠加层。图片请求、解码和 overlay 更新完成顺序任意都不能产生错帧叠加。

运行 WebSocket 数据面每帧只发送小型 `updateDataModel`，路径按 `/flows/{flowId}/latest` 和 `/queues/{queueUuid}` 生成，内含 `flowId,frameSeq,frameId,imageUrl,width,height,overlays,regionCount,okNg,updatedAt,runId,source`。趋势和通信事件独立批次推送，统计指标只发送变更。取消/换项目时清理对应订阅。图像走 HTTP 二进制，不走 base64 WebSocket。

Binding Spec 是独立版本化 JSON，不伪装为 A2UI 定义。它确定组件、数据路径与服务端能力的关系，禁止用组件 label 做路由。

```typescript
type BindingSpec = {
  schemaVersion:"1.0"; documentId:string; revision:number;
  bindings: ReadBinding[];
  actions: ActionBinding[];
  paramBindings: ParameterBinding[];
};
type ReadBinding = {
  id:string; componentId:string; propPath:string; dataPath:string;
  source:{schemeId:string;flowId:string;nodeId:string;portId:string};
  valueType:"string"|"number"|"boolean"|"object"|"array";
  staleAfterMs:number; nullable:boolean;
};
type ActionBinding =
  | {
      id:string; componentId:string;
      actionName:"trigger.run"|"stats.clear"|"engine.stop";
      scope:{flowIds:string[]; role:"operator"|"designer"};
      confirm:boolean; cooldownMs:number;
    }
  | {
      id:string; componentId:string; actionName:"param.reset";
      bindingId?:string; scope:"scheme"|"flow"|"node";
      target:{flowId?:string;nodeId?:string};
    };
type ParameterBinding = {
  id:string; componentId:string; flowId:string; nodeId:string; parameterKey:string;
  dataPath:string; valueType:"integer"|"number"|"boolean"|"string";
  minimum?:number; maximum?:number; step?:number; enum?:unknown[];
  role:"designer"; apply:"next-run"|"idle-only"; previewable:boolean;
};
```

`bindings` 只读，帧、指标、队列和日志使用明确 nullability/staleAfter。`actions` 是按 `actionName` 判别的服务端白名单 union。执行动作分支仅含 `trigger.run`、`stats.clear`、`engine.stop` 及其 `scope:{flowIds,role}`、`confirm`、`cooldownMs`；参数重置分支为 `actionName:"param.reset"`，字段为 `bindingId?`、`scope:"scheme"|"flow"|"node"` 和 `target:{flowId?,nodeId?}`，scope 与 target 必须一致。设计时禁止 UIAgent 生成 stats.clear 或提升运行角色。`paramBindings` 对齐 Manifest 参数 UUID/key 与范围，必须通过服务器控制修订。A2UI 组件可在 Props 中写 DataBinding，但其 JSON Pointer 须与 BindingSpec 对应唯一组件属性、类型一致。两个对象原子保存；一方修改失败就整笔撤销。应用层从 BindingSpec 生成上述 DataModel 路径，不能单独由模型拼路径。

## 6. UIAgent 编排服务与内网 OpenAI 兼容网关

### 6.1 网关配置与密钥处理

服务端启动配置为 UIAGENT_LLM_BASE_URL、UIAGENT_LLM_API_KEY、UIAGENT_LLM_MODEL、UIAGENT_LLM_TIMEOUT_SECONDS、UIAGENT_LLM_MAX_TOKENS、`UIAGENT_LLM_ALLOWED_HOSTS` 和 `UIAGENT_LLM_ALLOW_LOOPBACK`。`UIAGENT_LLM_ALLOWED_HOSTS` 是管理员维护的主机名/CIDR 白名单，默认空。`UIAGENT_LLM_ALLOW_LOOPBACK` 默认 `false`，只有 M3 本机 mock 通过临时测试配置显式开启。base_url 只允许管理员配置的 HTTPS 网关或明确批准的内网 HTTP，禁止 URL `userinfo@`。HTTP 客户端强制 `follow_redirects=False`。每次连接先解析 DNS 并校验全部 A/AAAA 结果，任一解析 IP 不在白名单即拒绝，特别拦截 127.0.0.0/8、::1、::ffff:127.0.0.1、0.0.0.0/8、169.254.169.254、链路本地和其他非白名单目标。重定向响应不跟随，不能用重定向绕过解析校验。设置面板允许管理员临时输入 endpoint、model 和 API Key，仅在当前 FastAPI 进程内存测试连接，按标准 `Authorization: Bearer` 发送，不持久化、不回显、不进 SQLite、响应正文、异常、追踪或日志。浏览器输入后以空字段替换展示，API 只返回配置来源与已配置布尔值。审计日志脱敏 Authorization、API key、query secret 与提示中的凭据。测试失败仅呈现安全截断错误码，不返回原始 HTTP 请求。

网关请求使用 OpenAI Chat Completions 兼容 `base_url + /chat/completions`，发送 model、system/user messages、temperature=0、json_object 或网关支持的 JSON response format、有限 max_tokens。设置连通检查只打网关声明的模型列表或最小非敏感请求，不假造“生成成功”。配置改动以管理员 session revision 原子更新，热配置只影响下一请求。

### 6.2 Prompt、增量修改与模板上下文

输入只包含用户需求摘要、Manifest 的已支持节点/数据端口/参数、安全过滤后的 scheme displayName、当前 A2UI 文档与 BindingSpec、Catalog Schema 子集、对话修订与版本 ID。除用户明确引用的字段外不向模型提供本地绝对路径、TCP 原始 payload、隐藏拓扑附件或环境变量。系统 Prompt 强制纯 JSON object，禁止组件之外内容、代码、CSS、URL、任意绑定和动作。

首次或 regenerate 采用 `GenerateDocument` 结构一次输出完整 Surface 组件集合、绑定和自然语言说明草案。对话修改传递受限的 `ComponentPatch`，操作仅 addComponent、replaceProps、removeComponent、replaceBinding、moveGridItem、resizeGridItem。每项带符合 A2UI ComponentId 规则的 `targetComponentId` 和 expectedDocumentRevision。服务端在统一状态副本应用补丁、校验后提交单一新快照。模型不直接写 SQLite，不编辑任意 JSON Pointer。若当前版本不存在或 patch 过期，返回冲突并请求基于最新文档重生成。

Catalog Schema 以已注册 zod/JSON Schema 转为模型可读的子集，并与服务器严格校验器保持同源。每轮不超过 64 KiB 输出、32 个组件、128 个总 props、64 条 bindings、16 个 actions、64 个 paramBindings。组件树深度 8。

### 6.3 四道硬校验与自动修复

1. **A2UI 协议 Schema**，createSurface/updateComponents/updateDataModel 结构、version、RFC 4122 业务 UUID、独立 ComponentId、ComponentCommon、DynamicValue 与 1.0 Schema。UUID 与 ComponentId 分别按各自格式校验，拒绝额外 envelope fields。
2. **Catalog 白名单**，只允许 basic/v1 与 `https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json` 的精确组件名、props、枚举、大小上限和父子关系。拒绝未知 Catalog/组件/属性、原始 HTML、JS/CSS、外部 URL 与不安全 FunctionCall。
3. **引用完整性**，所有组件 id 唯一且 root 完整、ChildList 引用存在无环、所有 `@path` 存在且类型兼容、binding 指向已支持 Manifest UUID/port、参数值匹配 Schema、action 指向 BindingSpec 允许命令。禁止名称路由和无法区分的重名解析。
4. **组件类型与交互绑定一致性**，GridLayout items 的唯一子引用、网格尺寸和不重叠约束完整；VisionImageView 绑定 image props 与 overlay/frame 维度正确；TriggerButton action flowIds 受用户许可；ParamControlPanel 每控件与参数类型/范围/角色一致；其他组件传入值满足各 Props Schema。

后端校验器的 ComponentId、DynamicValue 和 Catalog Schema 入口统一走 `a2ui-core` 的 regex 包 ECMA-262 校验器。不得以 Python 标准库 `re` 作为 UAX #31 判断，也不得把裸 `jsonschema.Draft202012Validator` 当 A2UI 的唯一校验入口。前端 Zod 与后端 Pydantic 均从共享 fixture 生成或逐条对照。

检查失败时将稳定 error code、JSON Pointer、脱敏短描述及允许修正列表交模型，自动修复最多 2 轮（初生成后 retry count 1、2），每轮对完整候选再跑四道校验。模型请求超时、鉴权失败或修复后仍不合格均不写入，保留上一个有效文档，记录 generationId 和失败原因。不能用降级删除绑定或动作掩盖错误。

### 6.4 无网关规则生成器

规则生成器完全本机运行且使用同一 Schema/Binding 校验器。默认三工位页面包含顶部方案状态与 TCP badge、三个工位卡片、每工位图像与 overlay、OK/NG 灯、区域数与运行状态、总体累计总数/OK/NG/合格率、近 120 次趋势、最近 100 条结果表、通信日志、受控三工位触发和设计角色参数面板。data path 从 Manifest 类型安全生成，默认参数只开放白名单项，组件 ID 按 `root`、`c_` 加 32 位小写 hex 的 ComponentId 规则分配。可从空白创建，也可一键恢复完整默认页面。fallback 文档打 `generator=rules` 与模板版本，不伪装模型输出。

## 7. 前端工作台与可视化画布微调

### 7.1 双模式

- **设计模式**，左栏方案与 flow/node/端口浏览器，中间网格画布和选中组件，右栏 UIAgent 对话与属性面板双 Tab；顶部显示引擎状态、数据源、文档版本和保存状态。默认桌面 1440×900，响应式窄屏转为抽屉，禁止挤压 HMI 内容。
- **产线运行模式**，隐藏方案浏览器、网关配置、自然语言面板、调参和文档编辑器，纯净全屏 HMI。保留按服务端角色授权的工位触发、状态、图像与通信告警。页面切换不重置引擎和 A2UI data。
- 属性 Tab 只显示 Manifest 标为 writable 的参数。缺陷/ synthetic 资源标记始终可见，运行态不会通过 CSS 隐藏。
- 四个同名“事件触发”控件显示 `事件触发 · {receiveEvent.name} → {targetFlowNames}`，在列表密集时追加 UUID 短后缀。按钮 action 仍提交 trigger UUID，禁止按显示名路由。

### 7.2 统一文档状态与双向同步

编辑器状态的唯一源为 `{a2uiDocument,bindingSpec,documentRevision,schemeRevision}`。UI 只读投影和浏览器 DOM 均不是持久化状态。

1. GridLayout 在 A2UI surface 结构的显式 Props.items 保存 `{componentId,x,y,w,h}` 整数格，x/y 从 0 开始。`items` 是唯一子引用，不能再生成 children。初始为 12 列、8 行、gap=12px，组件最小 w/h 按组件 Schema 定义。拖动每 8px 网格映射一步，resize 可键盘调整，边界不可越界，碰撞用稳定的最邻近空格搜索，上限 32 项。
2. 拖放、resize 和右侧属性编辑都生成同一 reducer command。组件 Schema、BindingSpec 与 DataModel 同一事务检查后再提交。任何失配则显示原因并撤销该事务。
3. 属性编辑 title、binding、状态颜色、阈值颜色和参数控件范围要改实际 A2UI Props 或绑定定义。范围编辑须以 Manifest 为上限，组件外观不能伪造设备结果。
4. `ActionBridge` 是 A2UI action 的唯一前端出口。它校验 `surfaceId`、ComponentId、action binding 和角色后，把 `trigger.run`、`stats.clear`、`engine.stop`、`param.propose`、`param.reset` 映射到对应 REST，或只在服务端显式允许时调用 `POST /api/v1/surfaces/{surfaceId}/actions`。三个执行动作使用 5.3 中相同的执行分支字段与类型，不能与 reset 分支混用。A2UI action 不能直接改 DataModel。
5. 试算预览通过独立 `POST /schemes/{schemeId}/flows/{flowId}/preview` 提交临时值，不修改 `parameterRevision`、产线 DataModel、队列、统计或游标；结果只通过带 `preview:true` 的事件刷新 `/previewSessions/{sessionId}`。预览草稿不得直接更新产线组件 DataModel。
6. 正式参数提交通过 `PATCH /schemes/{schemeId}/parameters`，每次将单条 `{bindingId,value}` 交给 ActionBridge，并携带 `expectedSchemeRevision` 与 `expectedParameterRevision`；ActionBridge 按绑定解析成 REST 的 `changes` 项。服务端返回接受值和新 `parameterRevision` 后，前端才通过 `updateDataModel` 更新该控件，未接受的草稿不能覆盖 DataModel。`param.reset` 的 action binding 与 5.3 类型完全一致，使用 `{id,componentId,actionName:"param.reset",bindingId?:string,scope:"scheme"|"flow"|"node",target:{flowId?:string,nodeId?:string}}`，映射到带 revision 的 reset REST，不能伪装成普通 param.propose。
7. 对话 patch 也进入同一 reducer。服务端写入 optimistic concurrency revision，UI 根据提交响应更新 revision。后到响应必须按 generationId/documentRevision 忽略旧版本。
8. 每个用户操作生成前置快照，undo/redo 最多 100 步，快照≤5 MiB。编辑保存形成不可变版本 id，回滚新建版本而不删除历史。方案切换隔离文档。
9. `.imui.json` 包含 schemaVersion、documentId、sourceSchemeId/sourceSchemaVersion、sourceSchemeSha256、Catalog 版本、A2UI v1.0 messages/组件状态、BindingSpec、generator、createdAt 和 templateVersion。导入 JSON 限 5 MiB，四级校验运行完毕再入库。导出剥除用户信息、网关 base_url 的私密 path、token/key、临时 frame cache、TCP connectionId 和绝对本机映射根，仅保留必要端口占位配置。
10. 设计版本和文档快照保留最近 100 个或每项目 50 MiB，二者先到先淘汰旧快照，但当前版本不能删除。访问日志只记录版本 id，不将完整 prompt/密钥复制到系统日志。

保存与多标签冲突使用 If-Match revision。Undo/Redo 在待提交请求期间保持禁用，除非将待提交变更明确取消并等待服务端确认。

## 8. HTTP REST 与 WebSocket API 完整契约

REST 路由表中的路径均相对于 `/api/v1`，请求/响应 JSON UTF-8。浏览器会话使用 `uiagent_session` Cookie，属性固定为 `HttpOnly; Secure`（开发 localhost 可关闭 Secure）和 `SameSite=Strict`。每个变更请求必须带独立 CSRF Token，服务端比较 Cookie 会话绑定的 token。支持显式 Bearer Token 的非浏览器客户端，但不得混用两套身份。会话、角色和 CSRF 引导见下表。WS 握手必须校验 `Origin` 与会话，拒绝缺失、跨源或不在允许来源列表的 Origin，防止 CSWSH。最终帧资源路径为 `/api/v1/frames/{frameId}`，也必须通过同一会话鉴权，不能以图片 URL 公开访问。UUID 统一 RFC 4122 字符串，ISO 时间 UTC RFC3339。修改请求带 `Idempotency-Key` UUID 与 If-Match revision。未知字段拒绝，JSON 请求上限 1 MiB，模板与导入分别应用各自限制。

### 8.1 REST 路由

| 方法与路径 | 请求 | 成功响应及语义 |
| --- | --- | --- |
| `GET /health` | 无 | 进程存活、版本与 monotonic uptime，不返回环境变量 |
| `GET /ready` | 无 | DB migration、算子 registry、端口检查状态和 capabilities，依赖项失败 503 |
| `GET /session` | 无或现有会话 | 返回 `sessionId`、CSRF token、过期时间和角色，不返回 session Cookie 值 |
| `POST /session/login` | `{username,password}` 或部署的 SSO assertion | 设置 HttpOnly SameSite=Strict Cookie，返回角色与 CSRF token。生产必须接入部署方身份源，文档不含真实凭据 |
| `POST /session/logout` | CSRF | 撤销当前会话和 WS token，清理 Cookie |
| `GET /roles` | 会话 | 当前用户角色及允许的 schemes/flows |
| `POST /schemes/import` | multipart `.improject` 文件 | 201 `{schemeId,revision,manifest,diagnostics}`；UTF-8/JSON/格式上限与 Schema 检查，通过保真解析入库 |
| `GET /schemes` | page/cursor、limit 1..100 | `{items:[{schemeId,name,revision,sha256,createdAt}],nextCursor}` |
| `GET /schemes/{schemeId}` | 无 | `{scheme,sourceRevision}` 的脱敏执行摘要，不返回未授权绝对路径 |
| `GET /schemes/{schemeId}/manifest` | revision 可选 | 完整固定 revision 的 Capability Manifest |
| `PUT /schemes/{schemeId}` | `If-Match` + 原始 JSON | 方案编辑修订，重新解析且要求新旧未知字段可追溯 |
| `GET /schemes/{schemeId}/export` | `format=improject` | 200 `application/json`，回写在线已接受参数，附 SHA-256、Content-Disposition |
| `POST /schemes/{schemeId}/flows/{flowId}/trigger` | `{origin:"web"\|"tcp"\|"test",cycleId?:UUID}` | 202 `{runId,flowId,state,acceptedAt,schemeRevision,parameterRevision,statsEpoch}`，已运行可排队；重复 Idempotency-Key 返回原 run。预览不得走此路由 |
| `POST /schemes/{schemeId}/flows/{flowId}/preview` | `{parameterOverrides:[{nodeId,key,value}],assetId?:UUID,sessionId}` | `202 Accepted` `{previewRunId,previewSessionId,schemeRevision}`。完整预览图像与节点结果通过带 `preview:true` 的事件推送至 `/previewSessions/{sessionId}`。只读快照独立执行，不抢产线锁，不改变产线 DataModel、parameterRevision、队列、游标、统计或 TCP |
| `POST /schemes/{schemeId}/triggers/{triggerId}/execute` | `{origin:"web",cycleId?:UUID}` | 202，必须触发 UUID 在 Manifest 白名单且角色授权 |
| `POST /schemes/{schemeId}/engine/step` | `{flowId}` | 200 当前节点运行结果摘要与游标，不上传图像二进制 |
| `POST /schemes/{schemeId}/engine/resume` | `{flowId}` | 202 转 Running |
| `POST /schemes/{schemeId}/engine/stop` | `{scope:"flow"\|"all",flowId?:UUID}` | 200 `{stoppedRunIds,statsEpoch}` |
| `POST /schemes/{schemeId}/engine/reset-error` | `{flowId}` | 200 仅 Error→Idle |
| `POST /schemes/{schemeId}/stats/clear` | `{expectedStatsEpoch}` | 200 `{oldEpoch,newEpoch,previous:{total,ok},discardedRows}`，幂等 key 防重复清零 |
| `PATCH /schemes/{schemeId}/parameters` | `{expectedSchemeRevision,expectedParameterRevision,changes:[{flowId,nodeId,key,value}]}` | 200 `{parameterRevision,accepted,effectiveAfterRunId}`；全部或全不接受。只做原子提交，预览必须调用独立 preview 路由 |
| `POST /schemes/{schemeId}/parameters/reset` | `{bindingId?:UUID,scope:"scheme"\|"flow"\|"node",target:{flowId?:UUID,nodeId?:UUID},expectedSchemeRevision,expectedParameterRevision}` | 按白名单将指定范围原子恢复到导入值。scope 与 target 必须一致，不能越权扩大范围 |
| `GET /schemes/{schemeId}/settings` | 会话 | 运行设置、TCP 覆盖、广播策略和脱敏 PathMapper 映射 |
| `PUT /schemes/{schemeId}/settings` | `{expectedSchemeRevision,runtime,tcpOverride,broadcastPolicy,pathMapper}` | 200 新 scheme revision。运行中受影响项返回 409，原始 `.improject` 保真树不被覆盖 |
| `PUT /schemes/{schemeId}/tcp/override` | `{host,port,framing,allowBroadcast,expectedSchemeRevision}` | 200 新 revision，只允许 localhost 或管理员批准的绑定，不改原始源地址 |
| `DELETE /schemes/{schemeId}/tcp/override` | If-Match | 204 清除本地 TCP 覆盖，恢复未配置状态 |
| `PUT /schemes/{schemeId}/path-mapper` | `{expectedSchemeRevision,mappings:[{sourcePrefix,assetSetId}]}` | 200 规范化映射，最长前缀匹配并检查允许根 |
| `DELETE /schemes/{schemeId}/path-mapper/{mappingId}` | If-Match | 204 清除映射，仍被运行引用时 409 |
| `POST /schemes/{schemeId}/communication/retry` | `{eventId,connectionId?,payloadRef,expectedRevision}` | 202 `{retryId}`，仅重发已记录 payload，不重跑视觉、队列或统计事务 |
| `POST /schemes/{schemeId}/batches/{batchId}/retry` | `{expectedStatsEpoch}` | 202 `{batchId,retryId}`，只允许人工解除隔离并重试未提交 batch，已提交 batch 幂等返回 |
| `POST /schemes/{schemeId}/assets/sets` | `{name,expectedSchemeRevision}` | 201 `{assetSetId,name}` |
| `PUT /schemes/{schemeId}/assets/sets/{assetSetId}` | `{name,expectedSchemeRevision}` | 200 更新 assetSet 元数据 |
| `DELETE /schemes/{schemeId}/assets/sets/{assetSetId}` | If-Match | 204，仍被 flow 引用则 409 |
| `POST /schemes/{schemeId}/assets` | multipart 图片，`assetSetId` 只在 form field 出现一次 | 201 `{assets:[{assetId,sha256,width,height,source}]}`，magic、头部尺寸和受限 decode 验证。不得同时把 assetSetId 放入路径和 body |
| `GET /schemes/{schemeId}/assets` | `assetSetId` query、cursor | 图片集资产及分配、当前游标 |
| `PUT /schemes/{schemeId}/assets/sets/{assetSetId}/assignment` | `{flowId,loop}` | 200 新资产配置 revision，运行时 idle-only |
| `DELETE /schemes/{schemeId}/assets/{assetId}` | If-Match | 204，若被引用则 409 |
| `GET /frames/{frameId}` | session/Bearer + `Accept:image/jpeg\|image/webp` | 200 二进制、ETag、X-Frame-Id/X-Source，过期 410。缺少会话返回 401，不能公开匿名帧 URL |
| `POST /agent/chat` | `{schemeId,conversationId?,message,documentRevision,mode:"generate"\|"patch",gatewayProfile?}` | 200 `{generationId,documentRevision,messages,documentPatch,bindings,repairRounds,validation,explanation}`；失败保留旧文档 |
| `PUT /agent/gateway` | admin `{baseUrl,model,apiKey?,allowedHosts?,allowLoopback?}` | 200 `{revision,configured,baseUrlDisplay,model}`，热配置原子生效于下一请求，密钥只进内存或受控 secret store |
| `DELETE /agent/gateway` | admin + CSRF | 204 清除热配置与内存密钥，不删除审计中脱敏元数据 |
| `POST /agent/gateway/test` | admin `{baseUrl,model,apiKey}`，Key 只本次请求内存 | 200 `{reachable,model,latencyMs}`；响应无 apiKey 或 headers |
| `GET /agent/gateway/status` | admin | `{configured,source,baseUrlDisplay,model,revision}`，绝不返回 key |
| `GET /documents?schemeId=` | cursor/limit | 设计文档摘要与当前 revision |
| `POST /documents` | `{schemeId,name,a2uiDocument,bindingSpec,expectedSchemeRevision}` | 201 `{documentId,revision,validation}` |
| `POST /surfaces/{surfaceId}/actions` | A2UI action envelope，含 `bindingId`、`value`、expected revisions | 202 仅执行 ActionBridge 已注册的 REST 命令，返回 accepted revision，不接受任意路径或方法 |
| `GET /documents/{documentId}` | revision optional | 文档与绑定 Spec 快照 |
| `PUT /documents/{documentId}` | If-Match、完整规范化文档 | 原子保存并自动维护版本历史 |
| `POST /documents/{documentId}/rollback` | `{targetRevision,expectedRevision}` | 创建新 revision，指向旧快照内容 |
| `GET /documents/{documentId}/versions` | cursor | 版本 id、时间、操作者、摘要 |
| `POST /templates/import` | `.imui.json` multipart | 201 `{templateId,document,validation}`，先完成全部 Schema 校验 |
| `GET /templates/{templateId}/export` | 无 | 脱敏 `.imui.json` 附 SHA-256 |

所有错误统一为 `{error:{code,message,requestId,details?:[{path,code,message}]}}`。`message` 可展示，details 不含密钥和未经允许的本地路径。400 malformed、401 未认证、403 角色/allowlist 拒绝、404 UUID 不存在、409 revision/state/concurrency 冲突、410 frame 过期、413 上限、422 Schema/参数错误、429 并发限流、503 readiness/数据库或引擎不可用、504 模型网关超时。部分 TCP listener 故障返回 202 运行接收但带 `warning`，除非请求专门测试 listener。

### 8.2 WebSocket

`GET /ws/v1/schemes/{schemeId}?after={seq}` 只接受已认证 session 或显式 Bearer Token，经 Nginx `/ws/` 同源反代。握手校验 `Origin`、Cookie/Bearer、CSRF 握手 token、scheme 权限和 `Sec-WebSocket-Protocol`，Origin 缺失或不匹配即关闭。建立后 5 秒内要求 JSON `{type:"subscribe",topics:["engine","frames","queues","statistics","communication","documents"],flowIds?:[UUID],clientId:UUID}`。服务端事件环形缓冲固定容量 1000 条，单客户端出站队列固定上限 256 条或 4 MiB，慢消费者先合并可合并的 latest 指标，仍超过上限则发送一次 `stream.gap` 并关闭 1013。带 `preview:true` 的图像和节点结果只推送至订阅会话隔离路径 `/previewSessions/{sessionId}`，不能写入产线数据流。不得让单客户端阻塞视觉线程或其他客户端。

```json
{"type":"welcome","connectionId":"uuid","sessionId":"uuid","seq":10,"schemeRevision":4,"parameterRevision":8,"statsEpoch":2,"manifestRevision":3,"serverTime":"UTC"}
{"type":"engine.state","seq":1,"flowId":"uuid","state":"Running","runId":"uuid","nodeId":"uuid","at":"UTC"}
{"type":"frame.updated","seq":2,"flowId":"uuid","frameSeq":7,"frameId":"uuid","preview":false,"dataModel":{"imageUrl":"/api/v1/frames/uuid","width":1024,"height":1024,"overlays":[],"regionCount":0,"okNg":true,"source":"synthetic"}}
{"type":"queue.updated","seq":3,"flowId":"uuid","queueUuid":"uuid","depth":1,"capacity":256,"oldestWaitMs":0}
{"type":"statistics.updated","seq":4,"statsEpoch":0,"total":1,"ok":1,"ng":0,"rate":100}
{"type":"communication.event","seq":5,"direction":"receive","eventId":"uuid","triggerIds":["uuid"],"outcome":"matched","text":"weld_surface,trigger"}
{"type":"node.error","seq":6,"runId":"uuid","flowId":"uuid","nodeId":"uuid","code":"PARAMETER_ERROR","message":"…"}
{"type":"document.saved","seq":7,"documentId":"uuid","revision":2}
{"type":"stream.gap","fromSeq":8,"toSeq":15,"droppedCount":8,"reason":"ring_buffer_evicted"}
{"type":"snapshot","seq":16,"schemeRevision":4,"parameterRevision":8,"statsEpoch":2,"dataModel":{},"queues":[],"engine":{}}
{"type":"ack","seq":16,"clientSeq":16}
{"type":"heartbeat","seq":17,"serverTime":"UTC","deadline":"UTC"}
```

控制消息 Schema 固定为 `welcome`、`stream.gap`、`snapshot`、`ack`、`heartbeat` 以及客户端的 `subscribe`、`unsubscribe`、`ack`、`heartbeat`。`welcome` 必须携带 session 和三个 revision，`stream.gap` 必须带 fromSeq/toSeq/droppedCount/reason，`snapshot` 必须带同一 seq 下的 DataModel、队列和引擎摘要，`ack` 只确认已入客户端队列的 seq，`heartbeat` 不改变业务状态。客户端首版不通过 WS 直接触发、调参、清零或停止，统一走 REST，以获得 If-Match 与 Idempotency-Key。

服务端事件 seq 单调递增。断线后 `after` 小于环形缓冲最旧 seq 时先发 `stream.gap`，再发 `snapshot`。路由只使用 `flowId`、`queueUuid` 和 RFC 4122 `frameId`，禁止硬编码三工位名称和 `dq-weld` 这类非 UUID queueId。前端桥接统一为 `frame.updated`、`queue.updated`、`statistics.updated` 和 `updateDataModel`，每个事件都带 `flowId`，预览事件额外带 `preview:true` 并只写设计会话隔离路径。

## 9. M1–M4 里程碑与量化验收

所有阶段代码、测试和审查由单一主智能体执行。职责仍按验收角色分工。`全栈开发` 负责实现与自测，`代码审查` 对同一版代码和本文做只读审查，`部署测试` 负责容器化部署、Playwright/Chromium 真实浏览器验收、截图与日志。每个里程碑先完成可重复命令与对应测试，再开始后续层。所有数值阈值以本节为基线。

所有 M1–M4 的 Python、契约和集成命令必须既能在开发环境运行，也能在容器中一键复现。统一命令约定为 `docker compose -f docker-compose.yml -f docker-compose.test.yml --profile test run --rm test`，命令输出保存为验收证据。R1 第 4 节缺口在本轮的落点是：A2UI ComponentId/Catalog/Overlay fixture 进 M2，类型适配、转义、合成金样、数学边界和图片解压防线进 M1，预览隔离/缓存/ActionBridge/鉴权进 M3，WS gap/背压、真实浏览器、镜像 SOP 进 M4。

### 9.1 风险与后续确认

- **样本没有工件关联键**。FIFO 配对是可执行的默认实现，遇到工位漏触发、独立手动触发或设备重试可能把不同实物拼成一批。UI/仿真可按此基线开发。连接真实产线前，项目负责人须确认可以按 FIFO 配对，或提供跨工位唯一产品/工件 ID 与协议位置。
- **原视觉引擎算法口径没有随样本交付**。阈值跨 dtype 标度、`condition-check` 三元组范围、area 边界和格式转义采用本文可测试的兼容约定。M1 合成样本确保内部确定性，现场投产前仍需原引擎金样图与逐项结果对照；没有实测金样不得宣传数值完全一致。
- **TCP 帧分隔未定义**。样本 separator 只明确 CSV 字段，不是网络 frame boundary。LF/CRLF 是首版明确且可验证的本机默认。真实设备联调前须确认现场报文是否总以行终止符收尾，或提供其固定长度/长度头协议。
- **汇总 FIFO 不保证产品级一致**。all 触发注入同一旁路 cycleId，有利于审计，但旧消息和单工位触发仍按 FIFO 对齐。引入多 TCP 客户端时必须验证队列来源路由与允许广播策略。
- **发布包与参考仓库关联**。已验证 release 包含 v1.0 schema/runtime 路径，尚未验证每个 npm/PyPI wheel 字节与 UIAgent 采用的完整 Git commit 一致。M1 锁文件与 conformance fixtures 是最终裁决依据，不能宣称跨语言 100% 等价而省略测试。
- **原始方案指向非本机图片目录及监听地址**。未做项目级路径映射/绑定覆盖前不能原样运行。样本原始配置必须保留用于导出，开发运行时映射与监听 host/port 只写本机配置并在 UI 显示，不能猜测真实挂载路径。

### M1，方案解析与真实引擎核心

**文件范围**，`backend/`、`examples/`、`schemas/manifest/`、`tests/unit/`、`tests/integration/engine/`。在已有 Python 3.12 上创建项目局部 `.venv` 与 `pyproject.toml`/`uv.lock`，实现 parser、Manifest、14 个 Operator Registry、DAG、状态机、内存队列、全局变量、帧路径/上传/合成图、TCP Server 和 REST/WS 最小运行接口。本 M1 不创建 UI 页面或模型调用模块。

**验收指标**

- 示例原始 SHA-256 `a0ea7bc368ea3834f117d317de5d645940be3d52dfc72d7cc0925cefec428315`，导入 4 flow/51 node/52 execution edges/58 subscriptions/3 queues/2 variables/1 communication device/4 receive events/4 send events/4 triggers，manifest 稳定可重复。
- 所有边引用合法，cycle detector、未知算子阻断、跨 flow 与重名 UUID 测试覆盖率 100%。
- 14 个算子各有正常、错误、空/边界用例。threshold 255/256 与 32767/32440/128 测试稳定；condition-check boolean→format-text string 白名单适配、`0x5c 0x72 0x5c 0x6e` 单趟转义、真实 CRLF 不二次反转义、`%0d`、`if` 惰性分支测试覆盖；禁止 eval 的静态检查和恶意 AST 拒绝用例通过。
- 合成 OK/NG 金样三工位各 20 次重复像素哈希一致。OK 输入方差严格为 0，外圆面 Otsu 的 `region_count=0` 稳定，NG 面积与可见轮廓全通过。汇总等待严格验证单队列入队不会消费，三队列齐备恰执行一次。
- TCP 用真实 loopback 多 client 测试粘包/拆包/CRLF/LF/错误 UTF-8/超长/四种触发/回包，接口至少 100 条请求中无丢线误触。
- 连续 10000 次内存队列入队/消费不超 cacheRows，空队列有界 timeout，无 task 泄漏；连续 1000 个汇总 batch 统计恰等于输入；失败 TCP 人工重发不重复统计，隔离 batch 只有人工 retry 才恢复。
- 图像头部超过 16 Mpx 在 `cv2.imdecode` 前拒绝，`OPENCV_IO_MAX_IMAGE_PIXELS=16777216` 已在容器测试中断言。`pytest -q`、类型检查、lint、Schema conformance 和容器内同命令全绿；不安装全局包、不写真实凭据。

### M2，A2UI 渲染、Catalog、编辑画布与运行联动

**文件范围**，`frontend/src/a2ui/`、`frontend/src/catalog/vision/`、`frontend/src/editor/`、`frontend/src/features/`、`frontend/tests/`、`schemas/a2ui/`、`backend/src/uiagent/a2ui/`、`backend/src/uiagent/documents/` 与后端 Manifest、订阅及 document CRUD 接口。

**验收指标**

- Node 22/React 19 下 `npm ci`、TypeScript strict、lint、Vitest、production build 全通过，React 实际渲染 A2UI v1.0 create/update/delete 与 data binding，不使用私有协议别名。MessageProcessor 同时注册两个 Catalog，默认 vision URI 与 basic 组件 `@catalogId` 回退测试通过。
- 九个工业 Catalog 组件每个完整 Props Schema 有允许、拒绝和动态 binding 测试。ComponentId 的 UAX #31/XID_Start/XID_Continue、RFC UUID 混用拒绝、GridLayout 仅 items 子引用、Overlay 共享 fixture 的 Pydantic/Zod 逐条结论一致。四级校验中的前三层在线运行，组件类型层独立测试。
- 拖 1000 次与改 1000 次属性后 undo/redo 精确到完整文档哈希，保存加载 round-trip 同 hash；非法越界、碰撞、悬空 binding 100% 撤销。
- 前后端对同一 Catalog JSON conformance fixture 逐条结论一致，无被客户端接受而服务端拒绝时的 silent-save。
- `updateComponents` upsert 不会删除旧组件，拓扑删除、Undo/Redo、rollback、整页重生成均通过 deleteSurface+createSurface 原子重建测试。含 10Hz 更新持续 10 分钟，不断 WS、不增加重复 React Surface，不出现未取消订阅与 Console 异常。
- VisionImageView 在乱序 frameSeq/frameId、AbortController 取消、位图解码和 overlays 到达顺序随机时仍只提交同 frameId 双缓冲。源图固定 1 帧、展示帧池 `max(imageRows+2,12)` 和 SingleStep 短留策略有容量测试，HTTP/overlay 对齐测试全过。

### M3，UIAgent、网关、在线调参与触发全链路

**文件范围**，`backend/src/uiagent/agent/`、gateway settings routes、Binding/action service、parameter/reset/trigger/stats APIs，前端右栏 UIAgent、运行按钮、参数控件、通信监控与对应 unit/integration tests。

**验收指标**

- mock OpenAI-compatible gateway 覆盖连接失败/成功、超时、无效 JSON、一次/二次修复和安全拒绝。测试通过 `UIAGENT_LLM_ALLOW_LOOPBACK=true` 临时开启 mock，默认 false。白名单、DNS 全解析 IP、userinfo、禁止重定向和 loopback/链路本地拦截均有测试。所有生成文档四门校验生效，自动修复最多两轮且错误结果不覆盖旧 revision。
- 无 key 配置时规则生成完整三工位默认页，含组件、bindings、受控触发、统计、日志与调参；生成文档与模型文档共享全部校验。
- 在线调参对四类代表算子变更生效于 next run，旧 revision/类型越界/角色不足拒绝率 100%。独立 preview 路由验证无落库、只读快照、不抢产线锁，previewAssets/previewRunIds 映射正确，`preview:true` 事件只到设计会话，不增生产统计、不发 TCP、不消费 image cursor。
- ParamControlPanel 单条 `{bindingId,value}` 草稿、`param.reset` 以及 ActionBridge 到 REST 的映射全通过。单工位 trigger、all trigger、统计 clear、TCP trigger/回包端到端全通过。100 组乱序三队列入队每组三条对应事件仅累积一次。清零与旧 run race 不允许旧 epoch 污染新 epoch。
- Session Cookie HttpOnly/SameSite=Strict、CSRF、Bearer、frames 鉴权、WS Origin/CSWSH、运行设置、TCP 覆盖、PathMapper、失败 TCP 重发、隔离 batch 人工重试与 assetSet 增删路由均有契约测试。
- key 在客户端响应、SQLite、应用日志、访问日志和异常跟踪的自动扫描结果为 0；mock key 精确 grep 测试确认无回显。

### M4，真实浏览器、TCP 联调与部署文档

**文件范围**，`tests/e2e/`、`docker/`、`docker-compose.yml`、`docker-compose.test.yml`、`.env.example`、`scripts/`、`docs/`、完善的 health/readiness 和可观测性。使用 `docker compose up --build -d` 启动真实容器，再由 `部署测试` 用 Playwright/Chromium 走查。现场 TCP 需目标环境提供并授权，无法提供时不得将 mock 验收写成现场通过。

**验收指标**

- `docker compose up --build -d` 启动 frontend/nginx 与单进程 backend 容器，backend 同时暴露 HTTP 8000 和 TCP 15088，健康检查依赖顺序正确，compose test profile 能在镜像内一键运行单元、契约、集成和 E2E 前置检查。本次已有环境的 Docker builder/deploy 旧镜像处理按第 11 节执行并提供可复核记录。M4 只在实际部署得到批准后操作部署环境。
- Playwright 从导入方案 → 规则默认页 → 切设计/产线 → 拖/resize → 属性编辑 → Undo/Redo → 保存/回滚 → `.imui.json` 导出导入 → 模型对话/离线 fallback → 参数预览 → TCP/HTTP trigger → 三队列汇总 → 清零全路径点击并 assert 数据结果。
- WebSocket 自动化须验证 `welcome`、`subscribe`、`unsubscribe`、`ack`、`heartbeat`、`stream.gap` 和 `snapshot` 控制帧契约；当 `after < oldest_seq` 时必须收到 `stream.gap` 并用 `snapshot` 完成重同步。
- 慢消费者自动化须分别覆盖单客户端出站队列达到 256 条和 4 MiB 任一上限后的有界行为，确认发出一次 `stream.gap` 并以关闭码 1013 断开，且不阻塞其他客户端或视觉执行。
- 真实浏览器 DevTools Console error、uncaught rejection、React key warning 和未处理 A2UI renderer error 均为 0。UIAgent 自身 REST/WS 网络请求的非预期 4xx/5xx、WS unexpected close 和 HTTP 资源失败均为 0；拒绝路径由 Playwright 明确断言预期错误。验收附截图、compose 日志、健康检查和网络摘要。
- 生产构建依赖没有 CDN，浏览器离线加载本地 Catalog 成功，初始载入后 15 分钟 10Hz 指标更新无 crash；同机测试至少采集 1000 个 API/WS 时延样本及 100 个 1MP JPEG/WebP 帧请求，API p95 <250ms（不含模型与 OpenCV），WS 指标投递 p95 <100ms，帧请求 p95 <500ms，同时记录测试负载、p50 和最大值。
- 本机真实 TCP listener 在 loopback 上连续 100 次各触发 4 类协议，每类 100% 路由、回包可见，5 次分包/粘包均正确。现场协议未确认的 framing、旧系统阈值等差异作为明确风险报告。
- 部署 runbook 列出绑定、权限、密钥配置、端口占用、健康检查、回滚与镜像/构建缓存审计，无密钥示例值。镜像更新确认新实例健康后才定向清理旧镜像与缓存。

## 10. XVision 算子参考与插件映射

### 10.1 只读核查范围与可迁移设计

本节只读核查 `/home/hdzk/YangS01/XVision`，重点文件为 `doc/design/XVision软件技术开发文档.md`、`XVision/XvCore`、`XVision/XvData`、`XVision/XvDisplay`、`XVision/XvFuncCollection/XvFuncSystem` 和 `XVision/XvFuncCollection/XvFuncSystem/src/SystemXvFactoryPlugin.cpp`。引用文件路径均相对于 XVision 仓库根，XVision 目录在本轮不写入。XVision 技术文档把工程分为主工程、核心工程和辅助工程。XvCore 管理算子、流程和项目，XvData 提供可克隆的公共数据对象，XvDisplay 负责图像、文本和 ROI 交互，XvFuncSystem 通过插件工厂注册系统算子。

可迁移的设计要点如下。

1. `XvCore/include/XvFunc.h` 把算子身份、角色、类型、参数订阅、父子连接、输出端口、运行状态、运行消息和耗时统计放进统一基类。`XvCore/Core/XvFunc.cpp::runXvFunc` 在运行前后设置状态并用 `QElapsedTimer` 统计耗时，再通过 `sgFuncRunStart`、`sgFuncRunEnd` 和 `sgFuncResultUpdate` 发布生命周期事件。UIAgent 对应 `BaseOperator`，但以不可变 `RunContext` 和显式 `OperatorResult` 表达副作用。
2. `XvFlow` 维护算子字典和连接，运行前检查图合法性，支持单次、循环、停止和等待。UIAgent 将其映射为 DAG 校验、拓扑调度、`asyncio` flow lock 和单步游标。结构编辑锁在运行中关闭，符合 UIAgent 的 revision 和 idle-only 约束。
3. `XvData/include/XObject.h` 规定对象名称、显示名称、类型名、clone、getData/setData 和容器关系。`XImage.h`、`XPoint2D.h`、`XRotateRectRoi.h`、`XDetectionResult.h`、`XMatchResult.h`、`XSegmentationResult.h` 体现统一数据结构和结果基类。UIAgent 对应 `PortValue` 的 tagged union，值必须声明 `valueType`、尺寸/坐标系和可序列化投影，禁止以 Python `Any` 跨端口传递。
4. `XvDisplay/include/XvDisplayBaseRoiItem.h` 统一 ROI 的移动、更新、颜色、选中颜色和线宽，并由圆、椭圆、矩形和旋转矩形派生。UIAgent 将这些约定映射到共享 Overlay 的 stroke/fill/opacity/lineWidth 和原图坐标，显示层可以更新，算法输入保持不可变。
5. `SystemXvFactoryPlugin.cpp::getPlgXvFunc` 集中返回算子元对象，`getPlgXvFuncPresets` 注册有区别的模式预设。UIAgent 采用 `OperatorRegistry.register(role, contractVersion, factory, inputPorts, outputPorts, parameterSchema)`，注册时检查唯一 role/version、端口和 JSON Schema。参数与结果通过 Pydantic model 注册，运行时输出只能走 `PortValue`。
6. XvFunc 的 `runStatus`、`runMsg` 和 `runElapsed` 以及 XvFlow 的同类状态说明了每个算子和流程都要有可观察运行结论。UIAgent 统一记录 `status`, `errorCode`, `message`, `elapsedMs`, `runId`, `nodeId` 和 `metrics`，并把这些字段桥接到 `node.error` 与 `engine.state`，不把异常文本当作用户可执行指令。

### 10.2 `.improject` 14 类核心算子与 XVision 对照表

下表是实现时的参考边界。XVision 文件提供算法、参数边界或绘制约定的参考，样本 `schemaVersion: 6` 的节点、参数包装、端口和输出语义始终优先。若参考实现和样本冲突，保留 XVision 的安全边界思想，按样本契约实现兼容行为，并在 Manifest 诊断记录差异。

| `.improject` 算子 | XVision 参考实现 | 迁移的算法/参数/绘制要点 | 冲突裁决 |
| --- | --- | --- | --- |
| `image-load` | `XvFuncCollection/XvFuncSystem/ImageAcquisition/ImageAcquisition.cpp`、`.h` | 文件夹/文件采集、目录刷新、尾帧和读取失败状态。映射为 PathMapper、cursor 和 ImageValue source。 | 样本 `source_mode/source_loop/source_path` 与 contractVersion=3 优先，禁止引入相机模式。 |
| `to-gray` | `ImageProcessing/OImageColor.cpp`、`OpenCvImageUtils.cpp` | 使用 OpenCV 颜色转换，保留通道和 dtype 的明确行为。 | 样本只允许 BGR/BGRA/GRAY→灰度，拒绝 XVision 其他颜色转换模式。 |
| `binarization` | `ImageProcessing/OImageThreshold.cpp`、`.h` | `cv::threshold` 输入检查、有限参数、二值/反色思路。 | 样本的 fixed/otsu/adaptive、uint8/uint16 标度和 `threshold_used` 优先，不能套用 XVision 的 0..255-only 限制。 |
| `connected-components` | `MorphologyDetection/ORegionDetector.cpp` 的 RenderBlobs 分支 | connectivity、组件面积上下限、`connectedComponentsWithStats` 结果和 count。 | 样本 `min_area/max_area/keep` 及 RegionSet 输出优先，保留 labelId 稳定规则。 |
| `select-shape` | `ORegionDetector.cpp` 的 componentMinArea/componentMaxArea 与区域列表 | 区域过滤和保留候选结果的模式。 | 样本只按 area 过滤且不重算 connectivity，XVision 其他 circularity/inertia/convexity 不引入。 |
| `region-display` | `ORegionDetector.cpp` 的 RenderBlobs 绘制、`XvDisplayBaseRoiItem.h`、`XvDisplayCircleRoi.h`、`XvDisplayEllipseRoi.h`、`XvDisplayRotateRectRoi.h` | 轮廓、区域、圆、椭圆、旋转矩形的可视化，颜色和线宽可调。 | 样本的 Overlay flat union、原图坐标和 draw_* 开关优先，矢量与栅格不能双绘。 |
| `condition-check` | `DataProcessing/BaseDataBoolCalc.cpp`、`BaseDataBoolCalc.h` | 类型化布尔结果、显式比较和状态消息。 | 样本 `conditions` 行格式、all/any 和 boolean 输出优先，不接受 XVision 未声明的表达式。 |
| `format-text` | `DataProcessing/BaseDataStringProcess.cpp`、`.h` | 字符串处理、类型转换失败为可观察运行错误。 | 样本 items、有限转义、`%0d` printf 子集和 CRLF 口径优先，禁止任意 Qt/Python format。 |
| `string-compare` | `BaseDataStringProcess.cpp` 的 `EStringProcessType::IsEqual` / `EStringProcessType::IsNoEqual` 分支 | 字符串比较和失败状态。 | 样本全字符串、casefold 和 all-equal/any-equal 优先，不能引入 contains 默认语义。 |
| `logic-operation` | `DataProcessing/BaseDataBoolCalc.cpp` | and/or/xor/not 的类型化计算。 | 样本动态 operand 数量和 xor 奇偶优先，拒绝字符串 truthiness。 |
| `value-convert` | `DataProcessing/BaseDataStringProcess.cpp` 的 bool/int/real 转换与 `BaseDataWriter.cpp` | 转换失败返回状态，结果对象有明确类型。 | 样本 target_type、64 位边界、有限 float、向零截断和 hex_prefix 优先。 |
| `variable-calculation` | `DataProcessing/BaseDataIntCalc.cpp`、`BaseDataRealCalc.cpp`、`BaseDataBoolCalc.cpp` | 基本加减乘除、除零错误和结果类型。 | 样本受限 AST、惰性 if、无 bool 算术、64 位/finite 防线优先，不能照搬 C++ 算术溢出行为。 |
| `receive-data` | `Communication/TcpText.cpp`、`CommunicationOperatorBase.cpp` 与 `DataProcessing/BaseDataStringProcess.cpp` | TCP 文本 framing、UTF-8、maxBytes、通信取消和结果文本。 | 样本 data-queue 单列 `columns[0]`、预留事务和 outputs 映射优先，不读取“最后一条消息”。 |
| `send-data` | `Communication/TcpText.cpp`、`CommunicationOperatorBase.cpp`、`Communication/CommunicationTransport.cpp` | 连接超时、帧边界、payload、delimiter、字节数和取消状态。 | 样本 send event UUID、queue/global/device 三种 effect、CRLF 防重复和人工重发优先。 |

### 10.3 Phase 2+ 算子扩展路线图与插件接入规范

当前快照中的 `Location/` 与 `Segmentation/` 是空目录。Phase 2 先接入 `Measurement` 的 `GeometryCreate/GeometryMeasure`，完善 Point/Line/Circle/RotatedRect 的单位、容差和测量结果。Phase 2.1 接入 `TemplateRectification/OTemplateMatch`、`TemplateRectification/ORectification` 与 `MorphologyDetection/OPointFeature`，先支持模板资产 ID、特征点结果和旋转矩形校正。Phase 2.2 接入 `MorphologyDetection/` 的 `OMorphology`、`ORegionDetector` 其他模式和 `OCodeDetector`，沿用结构元素、kernel 奇数边界、轮廓/斑点/霍夫结果和 Overlay 规则。Phase 3 接入 `Onnx/NSemanticSegmentation` 和结果标签。Phase 3.2 接入 `Onnx/` 的 `NInference`、`NObjectDetection` 和 `NClassification`，模型文件只允许受控资产引用。每个阶段以独立 contractVersion 和 conformance fixture 发布，未知算子仍可保真导入但阻断运行。

插件必须满足以下接口，不能通过上传文件动态 import。

```python
class BaseOperator(Protocol):
    role: str
    contract_version: int
    input_ports: tuple[PortSpec, ...]
    output_ports: tuple[PortSpec, ...]
    parameter_model: type[BaseModel]

    def execute(self, inputs: Mapping[str, PortValue],
                parameters: BaseModel, ctx: RunContext) -> OperatorResult: ...

class OperatorRegistry(Protocol):
    def register(self, operator: BaseOperator) -> None: ...
    def resolve(self, role: str, contract_version: int) -> BaseOperator: ...
```

`OperatorResult` 必须只包含已声明的 typed `PortValue`、不可变 ImageValue/RegionSet、共享 Overlay、有限 metrics、诊断和待提交 effects。插件在注册时检查 role/version 唯一性、端口方向、Schema、最大输入和权限标签。`execute` 内不能直接写队列、变量、TCP、数据库或任意文件，effect 由调度器在 run epoch 和权限检查后一次提交。插件必须提供正常、空输入、边界、错误、确定性哈希、耗时和 Overlay fixture，注册参数的默认值、rawType、范围和单位。插件状态统一为 Pending/Running/Ok/Fail/Error，耗时使用单调时钟，错误消息脱敏。

## 11. 容器化部署、测试与镜像清理 SOP

### 11.1 镜像、端口和目录

本次只读核查发现可复用的本地基础镜像为 `python:3.12-slim`（ID `313cf8f190a1`）、`node:22-bookworm-slim`（ID `6e6261159fd3`）和 `nginx:1.27-alpine`（ID `6769dc3a703c`）。构建脚本必须先按精确标签、架构和配置查找它们，只有缺少符合条件的镜像才允许拉取。UIAgent 默认宿主机端口规划如下，启动前执行 `ss -H -tlnp` 再次检查，冲突直接失败。

| 服务 | 容器端口 | Compose 默认发布映射 | 说明 |
| --- | --- | --- | --- |
| frontend/nginx | 80 | `127.0.0.1:5188:80` | Web/Nginx 入口，同源反代 `/api/`、`/ws/`、`/api/v1/frames/` |
| backend | 8000 | `127.0.0.1:8188:8000` | FastAPI、WS 与健康检查 |
| backend | 15088 | `127.0.0.1:15088:15088` | 样本 TCP listener，与 8000 同属单进程 backend 容器 |

Compose 默认发布绑定严格为 `127.0.0.1:5188:80`、`127.0.0.1:8188:8000`、`127.0.0.1:15088:15088`。只有显式设置 `UIAGENT_FRONTEND_PUBLISH_HOST`、`UIAGENT_HTTP_PUBLISH_HOST` 或 `UIAGENT_TCP_PUBLISH_HOST` 才能放开对应的非回环监听。`8000` 与 `15088` 是单进程 backend 容器暴露的两个端口，与 2.1 的单实例架构一致，不拆成独立 TCP 容器。外部图片目录通过 `${UIAGENT_IMAGE_ROOT}` 只读挂载到 `/mnt/uiagent-images:ro`，示例文件通过 `./examples:/app/examples:ro` 挂载。SQLite、资产、帧和日志使用命名卷 `uiagent-data`、`uiagent-assets`、`uiagent-logs`，不把运行期数据写回源码目录。`.env.example` 只含空值或 `CHANGE_ME` 占位符，列出 `UIAGENT_LLM_BASE_URL`、`UIAGENT_LLM_MODEL`、`UIAGENT_LLM_ALLOWED_HOSTS`、`UIAGENT_LLM_ALLOW_LOOPBACK=false` 和不含真实密钥的 `UIAGENT_LLM_API_KEY=`。

### 11.2 Dockerfile 与 Compose 编排

`docker/backend.Dockerfile` 使用本地 `python:3.12-slim`，安装 OpenCV headless 所需最小运行库和锁定依赖，设置 `OPENCV_IO_MAX_IMAGE_PIXELS=16777216`，创建非 root 用户 `uiagent`，工作目录为 `/app`，只复制构建所需文件，启动单 worker Uvicorn。Docker `HEALTHCHECK` 统一请求已定义的 `http://127.0.0.1:8000/api/v1/health`，失败不读取密钥或环境变量。

`docker/frontend.Dockerfile` 第一阶段使用本地 `node:22-bookworm-slim` 执行 `npm ci` 和 Vite build，第二阶段使用本地 `nginx:1.27-alpine` 运行静态站点。Nginx 反代 `/api/`、`/ws/`、`/api/v1/frames/` 到同一 backend，显式透传 `Host`、`X-Forwarded-Host`、`X-Forwarded-Proto`、`If-None-Match`、Origin、Cookie、CSRF Header 和 Authorization。WebSocket 透传 `Upgrade`/`Connection` 头，并设置合理的二进制帧和超时上限，不把后端端口暴露到公网。前端构建不引用 CDN。

`docker-compose.yml` 定义独立 `uiagent-net`，backend、frontend 和 test 服务按 healthcheck 依赖顺序启动。Compose `ports` 默认映射为 `${UIAGENT_FRONTEND_PUBLISH_HOST:-127.0.0.1}:${UIAGENT_FRONTEND_PUBLISH_PORT:-5188}:80`、`${UIAGENT_HTTP_PUBLISH_HOST:-127.0.0.1}:${UIAGENT_HTTP_PUBLISH_PORT:-8188}:8000` 与 `${UIAGENT_TCP_PUBLISH_HOST:-127.0.0.1}:${UIAGENT_TCP_PUBLISH_PORT:-15088}:15088`。backend 使用非 root、只读根文件系统（临时目录单独 tmpfs）、内存/PIDs 限制和 JSON 日志轮转，单进程同时提供 8000 与 15088。frontend 只读挂载静态产物，examples 和外部图片目录只读挂载。`docker-compose.test.yml` 提供 `test` profile，挂载测试结果卷，启用 loopback mock 网关、合成图片和 Playwright Chromium 依赖，覆盖 backend unit/contract/integration 以及 frontend test。Compose 不停止或修改其他项目容器。

### 11.3 容器化测试与真实浏览器验收

镜像内一键复现命令是 `docker compose -f docker-compose.yml -f docker-compose.test.yml --profile test run --rm test`，必须运行单元测试、Overlay/A2UI conformance、REST/WS contract、DAG/TCP 集成和安全扫描。`部署测试` 使用 `docker compose up --build -d` 启动真实容器环境，再用 Playwright/Chromium 点击走查完整业务链路：导入 `.improject`，HTTP/TCP 触发，在线调参，自然语言生成或微调，画布拖拽同步，切换产线模式，验证设计会话和产线 DataModel 隔离。验收记录控制台 0 报错、网络 0 个非预期 ≥400 响应，截图和 compose 日志作为证据挂附。真实 TCP 不可用时只能报告 mock 验收，不能写成现场通过。

### 11.4 全局镜像与缓存清理 SOP

1. 重建或更新服务前执行 `docker ps` 和 `docker images --no-trunc`，记录服务当前容器和旧镜像 ID、标签、Digest、架构及引用容器。
2. 启动新镜像后等待 backend（HTTP 与 TCP listener）和 frontend 健康检查通过，再执行功能冒烟和真实浏览器验收。验收失败保留旧版本，不清理旧镜像。
3. 验收成功后，只定向删除本次服务被替换且没有容器或其他部署引用的历史镜像，以及能确认归属的 `<none>` 历史镜像。仍被容器或其他部署引用的旧镜像必须保留并在证据中说明原因。禁止清理数据卷和无关服务。
4. 清理闲置构建缓存，优先执行 `docker builder prune -f --filter "until=24h"`，磁盘紧张时结合 `--keep-storage`，保护近期可复用缓存。不要执行全局 `docker system prune`。
5. 最后执行 `docker images --no-trunc` 和 `docker system df`，复核没有本次过期的无标签镜像、构建缓存异常增长或数据卷丢失，并把旧镜像 ID、健康检查、冒烟、浏览器截图路径和日志路径写入 M4 验收证据。

## 12. R3 修订对照表

下表的行号按本文件最终保存版本生成。它用于 `代码审查` 快速定位，不代表本次已实现源码或已通过部署验收。

| 项目 | 落地章节与最终行号范围 |
| --- | --- |
| B1 ComponentId 与 RFC 4122 分离 | 5.2（545–566）、6.3（628–638）、7.2（652–672）、M2（784–796） |
| B2 Overlay 单一 JSON Schema 与 fixture | 4.2（280–324）、5.2（545–566）、M2（784–796） |
| B3 boolean→string 白名单适配 | 3.3（195–203）、4.3.8（382–393）、M1（770–783） |
| B4 format-text 转义与真实 CRLF | 4.3.8（382–393）、4.3.14（432–442）、M1（770–783） |
| H1 多 Catalog、默认 URI 与 `$defs` | 5.1–5.2（524–566）、6.3（628–638）、M2（784–796） |
| H2 updateComponents upsert 与原子重建 | 5.1（524–544）、7.2（652–672）、M2（784–796） |
| H3 GridLayout 唯一 items 子引用 | 5.2（545–566）、7.2（652–659）、M2（784–796） |
| H4 preview 隔离、兜底与并发锁 | 4.1（259–279）、4.4（443–470）、8.1（673–731）、M3（797–809） |
| H5 帧分层缓存与双缓冲 | 5.3（567–613）、M2（784–796） |
| H6 REST/WS/Action/鉴权契约 | 7.2（652–672）、8.1–8.2（673–754）、M3（797–809） |
| H7 SSRF 与 OpenCV 解压炸弹 | 4.7（510–523）、6.1（614–619）、11.2（899–906）、M1（770–783） |
| M1 合成 OK 零方差金样 | 4.7（510–523）、M1（770–783） |
| M2 rawType 无损回写 | 4.4（443–470）、3.4（204–258） |
| M3 receive-data 与 variable-calculation 边界 | 4.3.12–4.3.13（410–431）、M1（770–783） |
| M4 WS 控制消息、环形缓冲与背压 | 8.2（732–754）、M4（810–826） |
| M5 依赖、文件范围、reset 字段和角色 | 1.3（26–45）、2.2（90–129）、8.1（673–731）、9（755–769） |
| L1 JPEG/WebP 性能口径 | M4（810–826） |
| L2 四个“事件触发”消歧标签 | 3.2（184–194）、7.1（645–651） |
| L3 `%0d` 受限 printf | 4.3.8（382–393） |
| XVision 算子参考、14 类对照与 Phase 2+ | 10.1–10.3（827–886） |
| 容器化编排、真实浏览器和镜像清理 SOP | 2.3（130–143）、9/M4（755–826）、11.1–11.4（887–918） |
| R1 第 4 节测试缺口吸收 | 9 与 M1–M4（755–826） |
| R2-H1 Overlay 顶层互斥分支与 kind/geometry/text 绑定 | 4.2（280–324）、5.2（545–566） |
| R2-H2 健康检查、反代路径、请求头与回环默认绑定 | 2.3–2.4（130–151）、5.3（567–613）、8.1–8.2（673–754）、11.1–11.2（887–906） |
| R2-M1 ActionBinding 判别 union 与 param.reset | 5.3（567–613）、7.2（652–672）、8.1（673–731） |
| R2-M2 preview 202 契约及预览/提交隔离 | 4.1（259–279）、7.2（652–672）、8.1（673–731） |
| R2-M3 XVision 实测目录与扩展路线 | 10.1–10.3（827–886） |
| R2-M4 WS 控制帧、gap 重同步与 1013 背压验收 | 8.2（732–754）、M4（810–826） |
| R2-L1 assignment 路由及 REST 前缀统一 | 8.1（673–731） |
| R2-L2 Catalog 规范 URI 与 ComponentId 补充 | 1.1（9–19）、5.1–5.2（524–566）、6.3（628–638） |
| R2-L3 BMP/TIFF 解码前尺寸预检 | 4.3.1（327–330）、4.7（510–523） |
| R2-L4 XVision 枚举名、ComponentId 与本表行号 | 6.3（628–638）、10.2（840–860）、12（919–956） |

## 附录 A，示例节点与字段核对清单

样本所有 JSON key 的逐级读取以及每节点参数原包装均以 `examples/02_定子_全局触发_TCP_算法示例版.improject` 为唯一权威源。51 个节点共含 484 个参数项和 69 个不同参数 key。参数 Registry 需要的全量参数 key 并集如下，数值取值由 parser 每个 node 保存，不得从本表的业务摘要推断或覆盖。

| Operator | 参数 key 并集 |
| --- | --- |
| image-load | source_loop, source_mode, source_path |
| to-gray | （无） |
| binarization | block_size, invert, method, offset, threshold |
| connected-components | connectivity, keep, max_area, min_area |
| select-shape | color_seed, connectivity, feature, max, min |
| region-display | draw_bounding_rect, draw_centroid, draw_contour, draw_convex_hull, draw_fit_ellipse, draw_min_circle, draw_rotated_rect, feature, font_size, opacity, text_anchor, text_color, text_x, text_y |
| condition-check | conditions, font_size, mode, ng_color, ok_color, opacity, result_text, text_x, text_y |
| format-text | array_separator, element_separator, end_type, font_size, hex_output, items, ng_color, ok_color, opacity, result_text, separator, text_x, text_y |
| string-compare | expected, ignore_case, mode |
| logic-operation | operation |
| value-convert | decimals, hex_prefix, target_type |
| variable-calculation | expression, font_size, initial_value, initialize, name, ng_color, ok_color, opacity, output_type, result_text, text_x, text_y |
| receive-data | communication_device, data_queue, global_variable, key, outputs, row_num, source, split_info |
| send-data | communication_device, data_queue, end_enable, end_info, font_size, function_code, global_variable, hex_send, hex_to_hex_send, key, mapping, ng_color, ok_color, opacity, output_type, result_text, send_event_id, send_event_rule, split_enable, split_info, text_x, text_y, vision_device_type |

以下清单将每个节点 UUID 与算子契约版本、实例号和可选显示名对应，逐项核对 51 个节点。所有节点的完整参数 JSON、包装 type、value、enabled 及编辑器标记以相邻 examples 文件保真保存。


### 焊接面，cd8075e5-21fc-4635-aaf3-c06c3945e29e
- `cb159462-3f2e-4596-8076-72530e7afa44`，`indusmind.image-load@3`，instance=1，customName=（缺省）
- `c1dfb415-fb57-4a7e-b6ab-5cd06dc7230a`，`indusmind.binarization@2`，instance=1，customName=（缺省）
- `555a6184-1ad2-4550-a0a4-e9f0dd35996f`，`indusmind.format-text@1`，instance=1，customName=（缺省）
- `b8edb151-f4f4-40db-b2aa-e86cd6592be6`，`indusmind.send-data@4`，instance=3，customName=（缺省）
- `88a0e173-15ca-4c4d-b83c-fac943f3c3f2`，`indusmind.send-data@4`，instance=5，customName=（缺省）
- `961d0ded-0350-4393-979f-c1a028310b3c`，`indusmind.to-gray@1`，instance=1，customName=转灰度
- `bdf2f84b-15f0-4cf9-bc42-257c88273f6f`，`indusmind.connected-components@2`，instance=1，customName=（缺省）
- `4bf39e47-e344-4d3a-aa19-8b7666d518d3`，`indusmind.select-shape@2`，instance=1，customName=（缺省）
- `3dd2fd0d-e207-47bf-8689-7242e1a9d548`，`indusmind.region-display@1`，instance=1，customName=（缺省）
- `446d9fdf-25d4-4a44-8c32-eaf3b8698a4a`，`indusmind.condition-check@3`，instance=2，customName=（缺省）

### 皇冠面，0aeb453e-6053-4fff-8b74-ec3a530f2eed
- `a7708103-b2ce-427c-afa6-d08dc64dcff0`，`indusmind.image-load@3`，instance=1，customName=（缺省）
- `cbd58341-7236-4b85-8e66-a9a97f8729f4`，`indusmind.binarization@2`，instance=1，customName=（缺省）
- `4a98f3e3-6e33-4fd7-b336-1c63546d09a2`，`indusmind.send-data@4`，instance=1，customName=（缺省）
- `e988bb56-997a-4fb0-8e11-058c0a6989a4`，`indusmind.send-data@4`，instance=2，customName=（缺省）
- `e9179ad2-f682-425f-87d1-a05de72a2f01`，`indusmind.to-gray@1`，instance=1，customName=转灰度
- `ce15a0e0-1189-40da-b8f8-a5730f738662`，`indusmind.connected-components@2`，instance=1，customName=（缺省）
- `cc9407bc-c463-4477-b151-1e27ad4392da`，`indusmind.region-display@1`，instance=1，customName=（缺省）
- `b7e4591c-cb7f-4280-8610-fee67b835e94`，`indusmind.condition-check@3`，instance=2，customName=（缺省）
- `a8e0a11a-e5d8-46da-8679-73a38126cf7b`，`indusmind.format-text@1`，instance=2，customName=（缺省）
- `152f2d52-e024-40d1-a7be-57563576a5dd`，`indusmind.select-shape@2`，instance=2，customName=（缺省）

### 外圆面，f09e7230-4b28-4fa4-aab9-9eabf56c92b2
- `990a048c-bdbf-4493-9400-ee2c53c03c42`，`indusmind.image-load@3`，instance=1，customName=（缺省）
- `d17f58bd-b902-413b-baec-00cac93428f0`，`indusmind.binarization@2`，instance=1，customName=（缺省）
- `39d2ef06-8fe2-4341-830a-7d121ce714ed`，`indusmind.send-data@4`，instance=2，customName=（缺省）
- `3b0d8f5e-2b72-4412-b366-2c041347a74f`，`indusmind.send-data@4`，instance=4，customName=（缺省）
- `a1d40d5c-2020-406f-88f5-f2426b77b23f`，`indusmind.to-gray@1`，instance=1，customName=转灰度
- `9834d42f-37e6-40b4-bbcf-7bac510812d5`，`indusmind.connected-components@2`，instance=3，customName=（缺省）
- `7b487764-d078-4aac-b214-d62db8c82d34`，`indusmind.select-shape@2`，instance=1，customName=（缺省）
- `afa3324d-efe2-4bee-af7e-d9f90239e44b`，`indusmind.region-display@1`，instance=1，customName=（缺省）
- `67327983-7095-478f-8905-91e0f359c7d3`，`indusmind.condition-check@3`，instance=3，customName=（缺省）
- `45f23b2e-2e05-4958-be04-f910987238ee`，`indusmind.format-text@1`，instance=2，customName=（缺省）

### 三工位_结果汇总输出，a2af2ec4-d67b-4c22-8b43-8ed58d1bdd35
- `8b5caff4-b0e5-4d08-b293-71913df230e3`，`indusmind.receive-data@5`，instance=1，customName=读取焊接面结果
- `a21d5ad6-d213-42b5-94a9-0d1db59d13fb`，`indusmind.receive-data@5`，instance=2，customName=读取皇冠面结果
- `7a941585-f64a-487c-9fc8-4b9ff6c9d98b`，`indusmind.receive-data@5`，instance=3，customName=读取外圆面结果
- `6ef82499-8bf9-4eb9-8d53-1fb2befda854`，`indusmind.string-compare@1`，instance=1，customName=焊接面判定
- `cd92cf59-9e4b-488e-b645-dcd8e32255eb`，`indusmind.string-compare@1`，instance=2，customName=皇冠面判定
- `eef8bf6f-7f13-4b82-a334-6b0ea3f42069`，`indusmind.string-compare@1`，instance=3，customName=外圆面判定
- `1141634a-864d-4ea1-b831-65bc90992d92`，`indusmind.logic-operation@2`，instance=1，customName=三面总判定
- `3f5597b2-dea5-4c66-afb4-029a59cde13b`，`indusmind.receive-data@5`，instance=4，customName=读取历史累计
- `3574410e-a64b-4f01-b98c-6dfbd409a78b`，`indusmind.value-convert@1`，instance=1，customName=历史总数转整数
- `ad77c5a6-15e4-4d99-bdf7-d39e20562b00`，`indusmind.value-convert@1`，instance=2，customName=历史产品OK转整数
- `ca20a909-4de2-407e-8810-ec135ea851b1`，`indusmind.value-convert@1`，instance=3，customName=总结果转整数
- `13b86758-029f-4edf-a04d-c7bab10dcbd2`，`indusmind.variable-calculation@1`，instance=1，customName=累计产品总数+1
- `6185f43b-78e8-47ef-bb8b-4af5e49d91e0`，`indusmind.variable-calculation@1`，instance=2，customName=累计产品OK
- `fefd830f-c67e-43cf-bb2f-f553579cc0b9`，`indusmind.value-convert@1`，instance=4，customName=总数转文本
- `824ef95a-7ff9-4bb4-80fb-763a9a41b5fc`，`indusmind.value-convert@1`，instance=5，customName=产品OK转文本
- `dc232fa5-89ea-4ef5-bfa3-0cbfc490f1bf`，`indusmind.send-data@4`，instance=1，customName=写回产品总数
- `843cebce-3aac-4764-926c-98282720e356`，`indusmind.send-data@4`，instance=2，customName=写回产品OK
- `e4a2e44d-8636-4ece-b545-1f800112225b`，`indusmind.variable-calculation@1`，instance=3，customName=计算产品NG
- `9df6893c-e1ee-417b-b6f4-b1d394c601b5`，`indusmind.variable-calculation@1`，instance=4，customName=计算产品合格率
- `101cc0ae-a4b8-499a-b6df-970c4c199552`，`indusmind.format-text@1`，instance=1，customName=格式化汇总结果
- `f44adb2b-789a-40c8-bb7c-6a7c26c81311`，`indusmind.send-data@4`，instance=3，customName=TCP发送汇总结果

每流程所有节点 UUID、显示名、算子版本与参数值、边和订阅将直接随归档方案保留。读者或测试可用 `python -m json.tool`、`jq` 与对应完整源文件交叉检索，设计文档没有将节点表截断为摘要后再用于导入。关键分支的样本实例参数已在 4.3 和 4.5 明确锁定。


