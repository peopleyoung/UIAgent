# UIAgent 部署与运维手册（Deployment Runbook）

本文档对应 `docs/architecture-and-implementation-plan.md` §9 M4 与 §11，面向单机 Docker Compose 生产/预发部署与日常运维。

---

## 1. 端口绑定与非回环放开规范

UIAgent 默认**严格绑定本机回环地址 `127.0.0.1`**，不直接暴露至公网或局域网：

| 服务 | 容器端口 | 默认宿主机映射 | 放开非回环监听的环境变量 | 说明 |
| --- | --- | --- | --- | --- |
| `frontend` (Nginx) | `80` | `127.0.0.1:5188:80` | `UIAGENT_FRONTEND_PUBLISH_HOST` | Web 入口，同源反代 `/api/`、`/ws/`、`/api/v1/frames/` |
| `backend` (FastAPI) | `8000` | `127.0.0.1:8188:8000` | `UIAGENT_HTTP_PUBLISH_HOST` | HTTP REST、WebSocket 与健康/就绪检查 |
| `backend` (TCP) | `15088` | `127.0.0.1:15088:15088` | `UIAGENT_TCP_PUBLISH_HOST` | 工业视觉 TCP Listener（与 8000 同属单进程 backend 容器） |

- 仅在明确经过网络与安全审批后，才允许通过 `.env` 将上述 `*_PUBLISH_HOST` 设置为指定内网网卡 IP（不建议直接设为 `0.0.0.0`）。
- 端口覆盖变量：`UIAGENT_FRONTEND_PUBLISH_PORT`（默认 `5188`）、`UIAGENT_HTTP_PUBLISH_PORT`（默认 `8188`）、`UIAGENT_TCP_PUBLISH_PORT`（默认 `15088`）。

---

## 2. 权限、容器安全基线与密钥配置规范

### 2.1 容器安全基线
- **非 root 运行**：`backend` 容器使用非 root 用户 `uiagent` 运行单 worker Uvicorn。
- **只读根文件系统**：`backend` 与 `frontend` 均启用 `read_only: true`，仅挂载必要的 `tmpfs`（`/tmp`、Nginx 缓存与 PID 目录）以及命名卷（`uiagent-data`、`uiagent-assets`、`uiagent-logs`）。
- **资源与日志限制**：`backend` 限制 `mem_limit: 1g`、`pids_limit: 256`；`frontend` 限制 `mem_limit: 256m`、`pids_limit: 128`；均启用 `json-file` 日志轮转。
- **外部图片与示例只读挂载**：外部图片目录 `${UIAGENT_IMAGE_ROOT}` 只读挂载至 `/mnt/uiagent-images:ro`，示例目录 `./examples` 只读挂载至 `/app/examples:ro`。

### 2.2 密钥与环境变量配置（严禁硬编码真实密钥）
复制 `.env.example` 为 `.env` 并按需填写（`.env` 已被 `.gitignore` 忽略，严禁提交至 Git）：

```dotenv
UIAGENT_LLM_BASE_URL=
UIAGENT_LLM_API_KEY=CHANGE_ME
UIAGENT_LLM_MODEL=
UIAGENT_LLM_ALLOWED_HOSTS=
UIAGENT_LLM_ALLOW_LOOPBACK=false
UIAGENT_COMPOSE_SUBNET=172.30.0.0/24
UIAGENT_NGINX_CONTAINER_IP=172.30.0.2
UIAGENT_BACKEND_CONTAINER_IP=172.30.0.3
UIAGENT_TRUSTED_PROXY_CIDRS=172.30.0.2/32
UIAGENT_ADMIN_USERNAME=admin-operator
UIAGENT_ADMIN_PASSWORD=
UIAGENT_SESSION_SECURE=false
```

- 首次启动且账户库没有启用管理员时，必须配置 `UIAGENT_ADMIN_USERNAME` 与 `UIAGENT_ADMIN_PASSWORD`，也可使用 `UIAGENT_ADMIN_PASSWORD_SHA256` 代替明文密码变量。管理员建立后，密码以加盐 scrypt 保存。旧 `UIAGENT_DEV_*` 变量不会创建或提升账号。
- Nginx/backend 使用固定地址 `UIAGENT_NGINX_CONTAINER_IP` 与 `UIAGENT_BACKEND_CONTAINER_IP`，`UIAGENT_TRUSTED_PROXY_CIDRS` 只应包含可信反向代理地址。修改 Compose 子网或任一容器地址时同步调整这些变量。Uvicorn 关闭内建代理头解析，应用仅在 TCP 对端属于可信 CIDR 时采纳 Nginx 覆盖后的 `X-Real-IP`。
- Compose 固定 backend 为 `172.30.0.3`，frontend/Nginx 为 `172.30.0.2`。若本机 `uiagent-net` 仍使用旧地址分配或旧实例，请在计划维护时先执行 `docker compose down`（不要加 `-v`，以保留数据卷），再执行 `docker compose up --build -d`。本地 `.env` 中的非回环 HTTP 模型 Base URL 必须把对应主机或 IP 加入 `UIAGENT_LLM_ALLOWED_HOSTS`，否则 SSRF 安全策略会拒绝该网关。
- 模型单次请求默认超时为 50 秒，整次 UIAgent 对话（含修复轮）默认总预算为 105 秒，低于 Nginx 的 130 秒读超时。可以用 `UIAGENT_LLM_TIMEOUT_SECONDS` 与 `UIAGENT_AGENT_CHAT_TOTAL_TIMEOUT_SECONDS` 调整，但总预算最高限制为 120 秒。
- 离线/无模型网关场景下，保持 `UIAGENT_LLM_API_KEY=` 为空即可，系统自动回退至规则引擎生成默认页面。
- 禁止在日志、健康检查响应、错误详情或 SQLite 中记录任何密钥明文。

---

## 3. 启动前检查、启动与健康/就绪核验

### 3.1 启动前端口与本地基础镜像预检
```bash
bash scripts/preflight_check.sh
```
或手动检查端口占用：
```bash
ss -H -tlnp | grep -E ':(5188|8188|15088)\b' || echo "Ports 5188/8188/15088 are free"
```

### 3.2 启动服务与一键全栈自测
```bash
# 构建并启动服务（优先复用本地基础镜像）
docker compose up --build -d

# 容器内一键运行全栈测试（ruff + mypy --strict + pytest + frontend check）
docker compose -f docker-compose.yml -f docker-compose.test.yml --profile test run --rm test
```

### 3.3 健康检查（Liveness）与就绪检查（Readiness）
- **Liveness**（Docker `HEALTHCHECK` 与 Compose `depends_on: condition: service_healthy` 使用）：
  ```bash
  curl -fsS http://127.0.0.1:8188/api/v1/health
  # 预期：{"status":"ok","service":"uiagent","version":...,"uptimeSeconds":...}
  ```
- **Readiness**（校验 SQLite 可读写、数据目录可写、14 类算子注册完整、TCP Listener 状态；导入方案前返回 503，导入后返回 200）：
  ```bash
  curl -fsS http://127.0.0.1:8188/api/v1/ready
  # 预期包含 checks.sqliteReadWrite=true, checks.dataDirWritable=true, checks.operatorRegistry=true, checks.tcpListener=true
  ```
- **前端 Nginx 健康检查**：
  ```bash
  curl -fsS http://127.0.0.1:5188/healthz
  ```

---

## 4. 常见故障排查与版本回滚

### 4.1 常见故障排查
1. **端口冲突**：执行 `ss -H -tlnp` 定位占用进程，调整 `UIAGENT_*_PUBLISH_PORT` 或释放冲突端口。
2. **`/api/v1/ready` 返回 503**：
   - `NOT_READY`：尚未导入 `.improject` 方案；
   - `DEPENDENCY_UNAVAILABLE`：检查 `uiagent-data` 卷挂载权限或磁盘空间（`df -h`）。
3. **WebSocket 断开码 `1013`（Try Again Later）**：客户端消费速度慢于服务端推送，单客户端出站队列触发 256 条或 4 MiB 上限；客户端应重连并携带 `?after=<lastSeq>`，服务端将下发 `stream.gap` 与 `snapshot` 完成重同步。
4. **查看容器日志**：
   ```bash
   docker compose logs --tail=100 backend frontend
   ```

### 4.2 版本回滚步骤
在升级前务必记录旧镜像 ID（见第 5 节）。若新版本验收失败：
1. 停止新版本容器（**不删除命名卷**）：
   ```bash
   docker compose down
   ```
2. 将 `docker-compose.yml` 中的镜像标签切回上一稳定版本（或使用 `docker tag <OLD_IMAGE_ID> uiagent-backend:<prev>`），重新启动：
   ```bash
   docker compose up -d
   ```
3. 复核 `/api/v1/health`、`/api/v1/ready` 与前端 `/healthz` 恢复正常。

---

## 5. 容器镜像与构建缓存清理 SOP（§11.4）

1. **升级前记录旧镜像与容器**：
   ```bash
   docker ps
   docker images --no-trunc | grep uiagent
   ```
2. **启动新镜像并完成健康检查与测试验证**（验证失败时保留旧镜像，严禁清理）。
3. **验证通过后定向清理被替换的旧镜像与 `<none>` 悬空镜像**（不触碰数据卷及其他无关容器）：
   ```bash
   bash scripts/cleanup_images.sh <OLD_BACKEND_ID> <OLD_FRONTEND_ID> <OLD_TEST_ID>
   ```
   或手动执行：
   ```bash
   docker rmi <OLD_BACKEND_ID> <OLD_FRONTEND_ID> <OLD_TEST_ID>
   docker builder prune -f --filter "until=24h"
   ```
4. **清理后核验**：
   ```bash
   docker images --no-trunc
   docker system df
   ```
   确认无残留过期/`<none>` 镜像、闲置构建缓存已释放、且命名卷 `uiagent-data`/`uiagent-assets`/`uiagent-logs` 完好。

---

## 6. 风险边界声明（§9.1）

1. **本机 Loopback TCP 验证不等同于现场设备联调**：
   - 当前 `.improject` 样本仅定义了 CSV 字段分隔符，未明确定义网络层帧边界（framing）。首版默认采用 `LF`/`CRLF` 行终止符并在本机 loopback（`127.0.0.1:15088`）完成了 100×4 协议与分包/粘包压测。
   - **接入现场 PLC/工业相机前**，必须与现场工程师确认实际报文是否始终以 `LF`/`CRLF` 结尾，或提供定长/长度头 framing 协议。
2. **原视觉引擎金样图对照口径**：
   - 原视觉引擎算法口径未随样本交付；当前 Python + OpenCV 引擎在合成金样上保持 100% 确定性，但**现场投产前仍需使用原引擎金样图进行逐项结果对照**，未完成实测对照前不得宣称与原引擎数值完全等价。
3. **FIFO 三工位汇总配对**：
   - 样本无跨工位唯一工件关联键，当前采用 FIFO 齐备配对；接入真实产线前须确认是否允许 FIFO 配对或补充唯一工件 ID。
