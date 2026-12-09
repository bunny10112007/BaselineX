# Stage 1: Build React + Vite frontend
FROM node:22-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build


# Stage 2: Python 3.12 + Node 22 single-origin Cloud Run runtime
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    BASELINEX_CLOUD_MODE=true \
    PORT=8080

WORKDIR /app

# Install git + CA certs for GitHub repo imports and uv for deterministic dependencies
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

# Copy Node 22 runtime binary from Stage 1 for isolated JS/TS parity sandboxes
COPY --from=frontend-builder /usr/local/bin/node /usr/local/bin/node

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --extra postgres

COPY app ./app
COPY --from=frontend-builder /frontend/dist ./frontend/dist

# Keep /app owned by root (read-only to non-root user); only artifacts dir and /tmp are writable
RUN addgroup --system baselinex \
    && adduser --system --ingroup baselinex baselinex \
    && mkdir -p /app/.baselinex-artifacts \
    && chown baselinex:baselinex /app/.baselinex-artifacts \
    && chmod 1777 /tmp

USER baselinex

EXPOSE 8080

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
