# UIAgent 前端运行镜像（uiagent-v2-frontend）
# 构建上下文是仓库根目录：后端 catalog JSON 直接拷进 src/generated，保证前后端同一份目录。
FROM node:22-bookworm-slim AS build

ENV NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false

WORKDIR /app/frontend

RUN npm config set registry https://registry.npmmirror.com/

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
COPY backend/src/uiagent/a2ui/catalog/vision_catalog.json ./src/generated/vision_catalog.json

RUN npm run build

FROM nginx:1.27-alpine AS runtime

COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/frontend/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=5 \
    CMD wget -q -O /dev/null http://127.0.0.1/healthz
