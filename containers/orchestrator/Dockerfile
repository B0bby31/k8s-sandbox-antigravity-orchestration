# syntax=docker/dockerfile:1

FROM debian:trixie-slim AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        python3.13-venv \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/bin/python3.13 -m venv /opt/venv

WORKDIR /build

COPY pyproject.toml ./
COPY src ./src

RUN /opt/venv/bin/pip install --no-cache-dir . \
    && /opt/venv/bin/pip uninstall -y pip \
    && find /opt/venv -type d -name "__pycache__" -exec rm -rf {} + \
    && chmod -R a+rX /opt/venv

COPY policies/GEMINI.md /app/policies/GEMINI.md
RUN chmod 0755 /app /app/policies \
    && chmod 0444 /app/policies/GEMINI.md


FROM gcr.io/distroless/python3-debian13:nonroot

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:/usr/bin:/bin" \
    POLICY_FILE="/app/policies/GEMINI.md"

WORKDIR /app

COPY --from=builder --chown=65532:65532 /opt/venv /opt/venv
COPY --from=builder --chown=65532:65532 /app/policies /app/policies

USER 65532:65532

EXPOSE 8080

ENTRYPOINT ["/opt/venv/bin/python3", "-m", "uvicorn", "orchestrator.app:app", "--host", "0.0.0.0", "--port", "8080"]
