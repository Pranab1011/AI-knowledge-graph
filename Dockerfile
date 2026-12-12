# One image for every role. Choose the role with the command:
#   docker run IMAGE serve            # MCP server on $PORT (default 8080)
#   docker run IMAGE worker           # saved events -> graph
#   docker run IMAGE jobs             # connectors on their schedules
#   docker run IMAGE jobs --once      # one pass, for an outside scheduler (Railway cron)
#   docker run IMAGE migrate          # create or update the schema, then exit
#   docker run IMAGE doctor
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY context_engine ./context_engine
RUN pip install --no-cache-dir --prefix=/install ".[s3]"

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    GRAPHITI_TELEMETRY_ENABLED=false \
    STORAGE_PATH=/data/objects \
    CONTEXT_HEALTH_DIR=/tmp/context-engine \
    PORT=8080
COPY --from=build /install /usr/local
RUN useradd --create-home --uid 10001 engine && mkdir -p /data/objects /tmp/context-engine \
    && chown -R engine /data /tmp/context-engine
USER engine
WORKDIR /home/engine
VOLUME ["/data"]
EXPOSE 8080
# Every long-running role beats a file while its loop is alive; one-shot commands exit before this matters.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["context-engine", "health"]
ENTRYPOINT ["context-engine"]
CMD ["serve"]
