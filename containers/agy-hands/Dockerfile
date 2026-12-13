# syntax=docker/dockerfile:1

FROM --platform=$BUILDPLATFORM debian:trixie-slim AS cli-fetcher

ARG TARGETARCH
ARG KUBECTL_VERSION="v1.32.3"
ARG HELM_VERSION="v3.17.2"

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "${TARGETARCH}" in \
        amd64|arm64) ;; \
        *) echo "Unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    mkdir -p /tmp/cli /out; \
    curl -fsSL -o /out/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl"; \
    curl -fsSL -o /tmp/cli/kubectl.sha256 "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl.sha256"; \
    echo "$(cat /tmp/cli/kubectl.sha256)  /out/kubectl" | sha256sum -c -; \
    chmod 0555 /out/kubectl; \
    curl -fsSL -o /tmp/cli/helm.tar.gz "https://get.helm.sh/helm-${HELM_VERSION}-linux-${TARGETARCH}.tar.gz"; \
    curl -fsSL -o /tmp/cli/helm.tar.gz.sha256 "https://get.helm.sh/helm-${HELM_VERSION}-linux-${TARGETARCH}.tar.gz.sha256sum"; \
    echo "$(cut -d' ' -f1 /tmp/cli/helm.tar.gz.sha256)  /tmp/cli/helm.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/cli/helm.tar.gz -C /tmp/cli "linux-${TARGETARCH}/helm"; \
    mv "/tmp/cli/linux-${TARGETARCH}/helm" /out/helm; \
    chmod 0555 /out/helm; \
    rm -rf /tmp/cli


FROM debian:trixie-slim AS py-builder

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


FROM debian:trixie-slim AS runtime

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        curl \
        gh \
        git \
        jq \
        openssh-client \
        python3.13 \
        ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/sbin/groupadd --gid 1000 hands \
    && /usr/sbin/useradd --uid 1000 --gid 1000 --create-home --home-dir /home/hands --shell /bin/bash hands \
    && mkdir -p /workspace \
    && chown -R 1000:1000 /workspace /home/hands

ENV HOME="/home/hands" \
    PATH="/opt/venv/bin:/usr/local/bin:/usr/bin:/bin" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WORKSPACE_ROOT="/workspace" \
    REPO_DIR="/workspace/repo" \
    MCP_HOST="0.0.0.0" \
    MCP_PORT="8000" \
    MCP_PATH="/mcp"

COPY --from=py-builder --chown=1000:1000 /opt/venv /opt/venv
COPY --from=cli-fetcher --chmod=0555 /out/kubectl /usr/local/bin/kubectl
COPY --from=cli-fetcher --chmod=0555 /out/helm /usr/local/bin/helm

USER 1000:1000

WORKDIR /workspace

EXPOSE 8000

ENTRYPOINT ["/opt/venv/bin/python3", "-m", "agy_hands.server"]
