FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

RUN for pkg in laborchestrator labscheduler pythonlab; do \
        dir="/opt/venv/lib/python3.12/site-packages/$pkg/logs"; \
        mkdir -p "$dir" && chmod 1777 "$dir"; \
    done

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/api/state', timeout=4)"

# 0.0.0.0, because a container's loopback is not reachable from the host.
CMD ["python", "otto.py", "--gui", "--host", "0.0.0.0", "--no-browser"]
