# One image for every role; the command picks the role (see README).
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY ai_knowledge_graph ./ai_knowledge_graph
RUN pip install --no-cache-dir --prefix=/install ".[s3]"

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    GRAPHITI_TELEMETRY_ENABLED=false \
    STORAGE_PATH=/data/objects \
    CONTEXT_HEALTH_DIR=/tmp/ai-knowledge-graph \
    PORT=8080
COPY --from=build /install /usr/local
RUN useradd --create-home --uid 10001 engine && mkdir -p /data/objects /tmp/ai-knowledge-graph \
    && chown -R engine /data /tmp/ai-knowledge-graph
USER engine
WORKDIR /home/engine
VOLUME ["/data"]
EXPOSE 8080
# Every long-running role beats a file while its loop is alive; one-shot commands exit before this matters.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["ai-knowledge-graph", "health"]
ENTRYPOINT ["ai-knowledge-graph"]
CMD ["serve"]
