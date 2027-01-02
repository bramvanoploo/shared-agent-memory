FROM node:22-alpine AS web-build
WORKDIR /web
RUN corepack enable && corepack prepare pnpm@12 --activate || npm install -g pnpm
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN mkdir -p /src/memstore/web && pnpm build

FROM python:3.12-slim
WORKDIR /app
# requirements.txt is generated from uv.lock (`uv export --frozen --no-dev
# --no-emit-project -o requirements.txt`) so rebuilds install the exact
# locked+hashed runtime versions, not whatever pip resolves on build day.
# Regenerate it when deps change.
COPY pyproject.toml requirements.txt ./
COPY src/ src/
COPY --from=web-build /src/memstore/web src/memstore/web
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps .
RUN groupadd -g 1000 app && useradd -u 1000 -g app -M -s /usr/sbin/nologin app \
    && mkdir -p /data && chown 1000:1000 /data
USER 1000
ENV MEMORY_DB=/data/memory.db \
    MEMORY_CONFIG=/config/config.toml \
    EMBED_URL=http://memory-embed:8080 \
    EMBED_MODEL=qwen3-embedding-0.6b
EXPOSE 8787
CMD ["python", "-m", "memstore.service"]
