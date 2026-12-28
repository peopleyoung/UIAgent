# 部署与运维（Docker Compose 整栈）

M2 交付形态：一个 Compose 项目 `uiagent-v2`，两个常驻服务（`backend` + `frontend`），对外只暴露 **Web 5188** 与 **TCP 15088**。

## 1. 组件与端口

| 服务 | 容器内 | 宿主机 | 说明 |
| --- | --- | --- | --- |
| `frontend`（nginx 1.27-alpine） | 80 | `UIAGENT_WEB_HOST_PORT`（默认 5188，绑定 `UIAGENT_WEB_PUBLISH_HOST`，默认所有网卡） | SPA 静态资源 + `/api/` 反代到后端 + `/api/v1/ws` WebSocket 升级 |
| `backend`（python 3.12-slim） | 8000 | `UIAGENT_HTTP_HOST_PORT`（默认 18188，仅回环） | REST / WebSocket，仅供本机调试与自测 |
| `backend` TCP 服务 | `UIAGENT_TCP_PORT`（默认 5000，compose 不硬编码） | `UIAGENT_TCP_HOST_PORT`（默认 15088，绑定 `UIAGENT_TCP_PUBLISH_HOST`，默认所有网卡） | 外部设备/脚本按行发送触发文本 |
| `test` / `test-web` | — | — | `profiles: [test]`，一次性门禁容器，`run --rm` 用完即删 |

`/communication/status` 返回的 `hostPort` 就是宿主机映射端口，前端「队列与通信」抽屉里的局域网地址取 `window.location.hostname` + `hostPort`。

## 2. 启动

```bash
cd /home/hdzk/YangS01/UIAgent
docker compose up -d --build          # 首次或改过代码
docker compose ps                     # 两个服务都应为 healthy
curl -fsS http://localhost:5188/ -o /dev/null -w '%{http_code}\n'
```

`frontend` 依赖 `backend` 的健康检查（`service_healthy`），后端没起来时前端不会先启动。镜像只使用本机已有基础镜像（`python:3.12-slim`、`node:22-bookworm-slim`、`nginx:1.27-alpine`），npm 走 `https://registry.npmmirror.com/`，产物与镜像内**不引用任何外部 CDN**。

## 3. 环境变量

`.env`（密钥只放这里，不进仓库）；非密钥默认值写在 `.env.example` 并在 `docker-compose.yml` 里给默认值。

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `UIAGENT_WEB_HOST_PORT` / `UIAGENT_WEB_PUBLISH_HOST` | 5188 / 所有网卡 | 前端对外端口与绑定地址 |
| `UIAGENT_HTTP_HOST_PORT` | 18188 | 后端 HTTP 调试端口（固定只绑回环） |
| `UIAGENT_TCP_PORT` | 5000 | 容器内 TCP 监听端口 |
| `UIAGENT_TCP_HOST_PORT` / `UIAGENT_TCP_PUBLISH_HOST` | 15088 / 所有网卡 | 宿主机 TCP 映射 |
| `UIAGENT_IMAGE_HOST_DIR` | `./examples/sample-images` | 宿主机图片目录，只读挂载到容器 `/data/images` |
| `UIAGENT_ALLOWED_ORIGINS` | 空 | 额外放行的 Origin；同源请求不需要配置 |
| `UIAGENT_LLM_BASE_URL` / `UIAGENT_LLM_API_KEY` / `UIAGENT_LLM_MODEL` / `UIAGENT_LLM_ALLOWED_HOSTS` | 空 | 大模型网关（OpenAI 兼容）；`ALLOWED_HOSTS` 为空时 fail-closed，全部拒绝 |
| `UIAGENT_LLM_TIMEOUT_S` / `UIAGENT_LLM_MAX_TOKENS` | 180 / 8192 | 网关超时与输出上限 |

完整后端变量表见 `docs/api-contract.md` 第 11 节。

## 4. 本地图片目录映射

- 宿主机目录 → 容器 `/data/images`（**只读**），默认 `./examples/sample-images`，可用 `UIAGENT_IMAGE_HOST_DIR` 指向任意含图片的目录。
- 允许根目录由 `UIAGENT_IMAGE_ALLOWED_ROOTS` 控制，默认 `/data/images,/data/assets`；界面「选择图像目录」只能在这两个根下浏览，越界一律 `PATH_FORBIDDEN`。
- 界面上传的图片落在数据卷 `uiagent-v2-data` 的 `/data/assets/input-sets/<id>/`，重启不丢。
- 换目录后无需重建镜像：`docker compose up -d backend` 重新挂载即可；若目录里没有可用图片，图像加载节点会给出 `empty`/`error` 状态而不是静默成功。

## 5. 数据持久化

命名卷 `uiagent-v2-data`（挂载到 `/data`）保存：SQLite（`/data/db/uiagent.db`：草稿、已发布看板、版本、撤销栈、参数与来源覆盖、统计）、帧缓存、上传的图片集。`docker compose restart backend` 后草稿/发布版/版本号/参数覆盖全部保持。

## 6. 反向代理与同源

`docker/nginx.conf` 关键点（改动后必须重建前端镜像）：

- SPA：`try_files $uri $uri/ /index.html`；`/healthz` 直接 200。
- `/api/`：`proxy_pass http://backend:8000`，用 Docker 内置 DNS 解析后端名，透传 `Host $http_host`、`X-Real-IP`、`X-Forwarded-For`、`X-Forwarded-Proto`。
- `/api/v1/ws`：`proxy_http_version 1.1` + `Upgrade` / `Connection "upgrade"`，`proxy_read_timeout` / `proxy_send_timeout` 3600s。
- `client_max_body_size 200m;`（配方与图片上传）。

后端 `api/origin.py` 对 `POST/PUT/DELETE/PATCH` 与 WS 握手做同源判定：无 `Origin` 放行；`Origin` 的 `host:port` 必须等于 `Host`（或 `X-Forwarded-Host`）或命中 `UIAGENT_ALLOWED_ORIGINS`；否则 HTTP `403 ORIGIN_FORBIDDEN`，WS 握手直接以 HTTP 403 结束（`accept()` 之前 `close(4403)`，不升级）。**nginx 不透传 `Host $http_host` 会导致同源判定因端口丢失而拒绝。**

## 7. 门禁与验收命令

```bash
# 后端：pytest + ruff + mypy（容器内，退出码即门禁）
docker compose --profile test run --rm --build test sh -lc \
  'python -m pytest tests -o addopts= -q; ruff check src tests; ruff format --check src tests; mypy'
# 前端：tsc --noEmit + vitest
docker compose --profile test run --rm test-web
# 真实浏览器验收（Playwright 脚本已落盘在 tests/e2e/）
node tests/e2e/layout.mjs --base http://localhost:5188 --viewport 1920x1080 \
  --shots /tmp/uiagent-item-179/m2-shots --report /tmp/uiagent-item-179/m2-logs/layout.json
node tests/e2e/flow.mjs --base http://localhost:5188 --viewport 1920x1080 \
  --tcpHost localhost --tcpPort 15088 --wsHost localhost --wsPort 5188
```

`tests/e2e/` 里的 `tcp_trigger.py` / `ws_origin.py` / `ws_origin.mjs` 是原生 socket 探针（真实 TCP 触发、WS Origin 三态），不依赖第三方库。

## 8. 升级与回滚

```bash
docker compose build backend frontend   # 只重建改过的服务
docker compose up -d                    # 滚动替换，健康检查通过后前端才切流
```

- 不要执行 `docker builder prune -af` / `docker system prune -af`：会清掉同机其它项目（含原型预览）的缓存与镜像。
- 只想回滚看板内容时用 `POST /api/v1/board/rollback`（回滚到指定版本并发布为新版本），不要动数据卷。
- 端口冲突时改 `.env` 里的 `UIAGENT_WEB_HOST_PORT` / `UIAGENT_TCP_HOST_PORT`，不要改容器内端口。

## 9. 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| 页面能开但接口 502 | 后端未 healthy：`docker compose ps`、`docker compose logs backend` |
| WS 握手直接返回 403 | Origin 与 `Host` 不一致；确认 nginx 透传 `Host $http_host`，或把来源加进 `UIAGENT_ALLOWED_ORIGINS` |
| 「选择图像目录」为空 | `UIAGENT_IMAGE_HOST_DIR` 指向的目录没有图片，或不在 `UIAGENT_IMAGE_ALLOWED_ROOTS` 允许根下 |
| AI 编排报 `LLM_NOT_CONFIGURED` / `LLM_HOST_NOT_ALLOWED` | `.env` 里网关地址、密钥、模型、白名单四项必须齐全；白名单为空时一律拒绝 |
| AI 编排报 `BOARD_GENERATION_FAILED` | 模型输出没通过官方解析或看板校验，**不会写库**；看 `details.lastFailure`，可点「撤销上次修改」回到上一版草稿 |
| 拓扑节点出现「未支持算子」徽标 | 导入的配方里有注册表没有的算子；点「恢复示例配方」还原 |
| 生产监控显示「尚未发布看板」 | 当前方案从未发布过；回编排页点「一键发布」（或直接点生产监控并在确认框里选择发布）后再进入 |
| 看板卡片出现「未支持算子」提示条 | 该卡片绑定的节点引用了未注册算子（运行后 `status:"unsupported"` + `errorCode:"UNSUPPORTED_OPERATOR"`，或清单里 `supported=false`）；换算子或恢复示例配方 |
