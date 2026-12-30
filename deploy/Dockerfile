FROM python:3.12-slim
WORKDIR /app
# requirements.txt is generated from uv.lock (`uv export --frozen --no-emit-project
# -o requirements.txt`) so rebuilds install the exact locked+hashed versions,
# not whatever pip resolves on build day. Regenerate it when deps change.
COPY pyproject.toml requirements.txt ./
COPY src/ src/
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps .
ENV MEMORY_DB=/data/memory.db \
    MEMORY_CONFIG=/config/config.toml \
    EMBED_URL=http://memory-embed:8080 \
    EMBED_MODEL=qwen3-embedding-0.6b
EXPOSE 8787
CMD ["python", "-m", "memstore.service"]
