# maestro API — multi-stage build (Astral uv official pattern).
# Python 3.14; uv pinned to the version that generated uv.lock for format parity.

FROM python:3.14-slim AS builder

# Pinned uv (not :latest) for reproducible builds.
COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install dependencies only first (cached layer — deps change rarely).
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-install-project --no-dev

# Then the project itself.
COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# ---- Runtime stage: only the venv + app source, no build tooling ----
FROM python:3.14-slim

# Run as a non-root user rather than root. This is a local-only image, but
# running as root is a footgun if this Dockerfile is ever copied somewhere less
# local, so we set a least-privilege default here. UID 1000 matches the typical
# first human user on a Linux host, so the read-only kubeconfig mounted in from
# the host stays readable inside the container.
RUN useradd --create-home --uid 1000 app

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app

ENV PATH="/app/.venv/bin:$PATH"
WORKDIR /app
USER app

# Unique host port to avoid clashing with anything already on 8000.
EXPOSE 18800
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "18800"]
