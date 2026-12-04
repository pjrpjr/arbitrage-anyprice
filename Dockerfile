# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder

WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip \
    && pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim AS runtime

LABEL io.modelcontextprotocol.server.name="io.github.pjrpjr/arbitrage-anyprice"
LABEL org.opencontainers.image.source="https://github.com/pjrpjr/arbitrage-anyprice"
LABEL org.opencontainers.image.description="Read-only cross-market pricing inefficiency, GPU-vs-LLM arbitrage & resolution-rule firewall MCP server"
LABEL org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ANYPRICE_DB_PATH=/app/data/ledger.sqlite3

WORKDIR /app
COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels

RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser

ENTRYPOINT ["arbitrage-anyprice-mcp"]
