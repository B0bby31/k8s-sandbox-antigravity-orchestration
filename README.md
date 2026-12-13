# Kubernetes Sandbox Antigravity Orchestration

Container images and runtime components for running isolated Antigravity CLI (`agy`) subagents on Kubernetes using [`kubernetes-sigs/agent-sandbox`](https://github.com/kubernetes-sigs/agent-sandbox).

## Architecture Overview

Each task splits reasoning ("Brain") from execution ("Hands") across two separate Kubernetes namespaces so untrusted repository execution pods never hold Google OAuth credentials:

1. **Orchestrator (`containers/orchestrator/`, implemented):** Lightweight FastAPI dispatcher running in `agent-orchestrator`. Holds no Google OAuth credentials and no `agy` binary. On `POST /tasks`, it:
   - Claims an isolated **Hands Sandbox** from a `SandboxWarmPool` in `agent-sandboxes` via `k8s-agent-sandbox`.
   - Creates an ephemeral per-task `ConfigMap` (`task-cfg-<task_id>`) containing `mcp_config.json` (routing exclusively to the claimed `hands.sandbox_id` through `sandbox-router`) and `GEMINI.md`.
   - Spawns an ephemeral **Brain Sandbox** (`agents.x-k8s.io/v1beta1` `Sandbox`) in `agent-orchestrator` that seeds its `emptyDir` home from the `agy-oauth-bundle` Secret and executes `agy -p`.
   - Waits for the Brain pod to reach `Succeeded`/`Failed`, collects logs, and tears down both sandboxes and the ephemeral ConfigMap.
2. **Brain (`containers/agy-brain/`, implemented):** Rootless distroless container (`gcr.io/distroless/cc-debian13:nonroot`) packaging `agy` and a static Go entrypoint (`brain-runner`). Has no shell, Python, or package manager, hard-denies local/web tools via `/app/settings.json`, and executes reasoning turns exclusively over MCP.
3. **Hands (`containers/agy-hands/`, implemented):** Hardened non-root Debian Slim container running a stateless Streamable HTTP MCP server (`mcp>=2.0.0`) with workspace-confined tools (`run_command`, `read_file`, `write_file`, `edit_file`, `list_files`, `search_files`) and `git`, `gh`, `kubectl`, `helm`, `jq`, and `ripgrep`. Can be swapped out for other Streamable HTTP MCP sandbox images such as `ghcr.io/agent-infra/sandbox`.

### Bundled in Container vs. Static ConfigMap

Unlike the initial draft manifests, the Python application (`orchestrator`) and the Brain execution policy (`policies/GEMINI.md`) are baked directly into the orchestrator container image instead of being mounted from a static Kubernetes `ConfigMap`:

- **Versioned & testable:** Code and dependencies (`fastapi`, `uvicorn`, `kubernetes`, `k8s-agent-sandbox`) are packaged together and tested as a single immutable image.
- **No external ConfigMap coupling:** Each spawned Brain Sandbox receives its `GEMINI.md` and `mcp_config.json` inside its own ephemeral per-task `ConfigMap` (`task-cfg-<task_id>`), with no dependency on a static HelmRelease ConfigMap name.
- **Override-friendly:** Set `POLICY_FILE` if you want to mount a custom `GEMINI.md` at runtime without rebuilding the image.

## Orchestrator Container (`containers/orchestrator`)

The container image is built on `gcr.io/distroless/python3-debian13:nonroot` (Python 3.13, numeric UID/GID `65532:65532`) with no shell, no package manager, and no root user, and is compatible with `readOnlyRootFilesystem: true`.

### Build

```bash
docker build -t <your-registry>/orchestrator-dispatcher:latest containers/orchestrator
```

### Run Unit Tests Locally

Requires Python `>=3.11` (matches the `3.13` distroless runtime below):

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e "./containers/orchestrator[dev]"
pytest -v containers/orchestrator/tests
```

### API Endpoints

- `GET /healthz` — Liveness probe (`{"status": "ok"}`).
- `GET /readyz` — Readiness probe; checks that `POLICY_FILE` exists (`200` or `503`).
- `POST /tasks` — Accepts `{"prompt": "...", "branch_prefix": "feat", "timeout_seconds": 900}` and runs a paired Brain + Hands task. Returns `200` with `TaskResult` on `Succeeded`, `500` on `Failed`, `504` on timeout, and `422` on invalid input.

### Configuration Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `ORCHESTRATOR_NAMESPACE` | `agent-orchestrator` | Namespace where Brain Sandboxes and per-task ConfigMaps are created |
| `SANDBOX_NAMESPACE` | `agent-sandboxes` | Namespace where Hands `SandboxClaim`s are created |
| `SANDBOX_WARMPOOL` | `agy-cluster-dev-pool` | `SandboxWarmPool` name for Hands Sandboxes |
| `SANDBOX_ROUTER_URL` | `http://sandbox-router.agent-sandbox-system.svc.cluster.local:8080` | Base URL for `sandbox-router` |
| `SANDBOX_MCP_PORT` | `8000` | Port exposed by the Hands MCP server |
| `SANDBOX_MCP_PATH` | `/mcp` | Path of the Hands Streamable HTTP MCP endpoint |
| `SANDBOX_WORKSPACE_DIR` | `/workspace/repo` | Repository path inside the Hands container passed to the Brain prompt |
| `SANDBOX_API_VERSION` | `v1beta1` | API version of `agents.x-k8s.io` `Sandbox` CRs |
| `BRAIN_IMAGE` | `agy-brain:latest` | Container image used for Brain Sandboxes |
| `BRAIN_MODEL` | *(unset)* | Optional `agy --model` override (`AGY_MODEL`) |
| `BRAIN_EFFORT` | *(unset)* | Optional `agy --effort` override (`AGY_EFFORT`) |
| `BRAIN_OUTPUT_FORMAT` | *(unset)* | Optional `agy --output-format` override (`AGY_OUTPUT_FORMAT`) |
| `OAUTH_SECRET_NAME` | `agy-oauth-bundle` | Secret containing `oauth-seed.tar.gz` or OAuth files |
| `POLICY_FILE` | `/app/policies/GEMINI.md` | Path to bundled Brain policy file inside the orchestrator container |
| `TASK_TIMEOUT_SECONDS` | `900` | Default per-task timeout (`30`–`7200`) |
| `SANDBOX_READY_TIMEOUT_SECONDS` | `180` | WarmPool claim readiness timeout (`10`–`1800`) |
| `POLL_INTERVAL_SECONDS` | `3.0` | Poll interval while waiting for Brain pod completion |
| `SAFETY_TTL_BUFFER_SECONDS` | `300` | Extra TTL buffer added to `shutdown_after_seconds` / `shutdownTime` |
| `BRAIN_RUN_AS_USER` | `65532` | UID for Brain Sandbox pod securityContext (distroless `nonroot`) |
| `BRAIN_RUN_AS_GROUP` | `65532` | GID / fsGroup for Brain Sandbox pod securityContext (distroless `nonroot`) |
| `LOG_LEVEL` | `INFO` | Python logging level |

### `bjw-s/app-template` HelmRelease Example

Because the Python package and `GEMINI.md` are bundled inside the image, no `configMaps` block or `/app` volume mount is required:

```yaml
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: orchestrator-api
  namespace: agent-orchestrator
spec:
  interval: 30m
  chartRef:
    kind: OCIRepository
    name: bjw-s-app-template
  values:
    controllers:
      orchestrator:
        replicas: 1
        serviceAccount:
          identifier: orchestrator
        pod:
          automountServiceAccountToken: true
          securityContext:
            runAsNonRoot: true
            runAsUser: 65532
            runAsGroup: 65532
            fsGroup: 65532
            seccompProfile:
              type: RuntimeDefault
        containers:
          app:
            image:
              repository: ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/orchestrator
              tag: latest
            env:
              ORCHESTRATOR_NAMESPACE: agent-orchestrator
              SANDBOX_NAMESPACE: agent-sandboxes
              SANDBOX_WARMPOOL: agy-cluster-dev-pool
              SANDBOX_ROUTER_URL: http://sandbox-router.agent-sandbox-system.svc.cluster.local:8080
              SANDBOX_API_VERSION: v1beta1
              BRAIN_IMAGE: ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-brain:latest
              OAUTH_SECRET_NAME: agy-oauth-bundle
            probes:
              liveness:
                enabled: true
                custom: true
                spec:
                  httpGet:
                    path: /healthz
                    port: 8080
                  initialDelaySeconds: 5
                  periodSeconds: 15
              readiness:
                enabled: true
                custom: true
                spec:
                  httpGet:
                    path: /readyz
                    port: 8080
                  initialDelaySeconds: 3
                  periodSeconds: 10
            securityContext:
              allowPrivilegeEscalation: false
              readOnlyRootFilesystem: true
              capabilities:
                drop: ["ALL"]
    service:
      orchestrator:
        controller: orchestrator
        ports:
          http:
            port: 8080
    serviceAccount:
      orchestrator:
        forceRename: orchestrator-api
    rbac:
      roles:
        orchestrator:
          enabled: true
          type: Role
          rules:
            - apiGroups: ["agents.x-k8s.io"]
              resources: ["sandboxes"]
              verbs: ["create", "get", "list", "watch", "delete"]
            - apiGroups: [""]
              resources: ["configmaps"]
              verbs: ["create", "get", "delete"]
            - apiGroups: [""]
              resources: ["pods", "pods/log"]
              verbs: ["get", "list", "watch"]
      bindings:
        orchestrator:
          enabled: true
          type: RoleBinding
          roleRef:
            identifier: orchestrator
          subjects:
            - identifier: orchestrator
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: orchestrator-sandboxes
  namespace: agent-sandboxes
rules:
  - apiGroups: ["extensions.agents.x-k8s.io"]
    resources: ["sandboxclaims"]
    verbs: ["create", "get", "list", "watch", "delete"]
  - apiGroups: ["agents.x-k8s.io"]
    resources: ["sandboxes"]
    verbs: ["get", "list", "watch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: orchestrator-sandboxes
  namespace: agent-sandboxes
subjects:
  - kind: ServiceAccount
    name: orchestrator-api
    namespace: agent-orchestrator
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: orchestrator-sandboxes
```

#### RBAC Notes (`k8s-agent-sandbox >= 1.0.14`)

- **`agent-orchestrator` `Role` / `RoleBinding`:** Rendered by `values.rbac` in the `HelmRelease`, paired with `pod.automountServiceAccountToken: true` (which `bjw-s/app-template` disables by default) and `serviceAccount.orchestrator.forceRename: orchestrator-api`. Grants `agents.x-k8s.io` `sandboxes` (`create`, `get`, `list`, `watch`, `delete`), core `configmaps` (`create`, `get`, `delete`), and core `pods` + `pods/log` (`get`, `list`, `watch`).
- **`agent-sandboxes` `Role` / `RoleBinding`:** Declared as standalone manifests alongside the `HelmRelease` because `values.rbac` only creates `Role`/`RoleBinding` objects in the release namespace (`agent-orchestrator`), avoiding widening permissions to a `ClusterRole`. Grants `extensions.agents.x-k8s.io` `sandboxclaims` (`create`, `get`, `list`, `watch`, `delete`) and `agents.x-k8s.io` `sandboxes` (`get`, `list`, `watch`) to `system:serviceaccount:agent-orchestrator:orchestrator-api`.

## Brain Container (`containers/agy-brain`)

The Brain image runs on `gcr.io/distroless/cc-debian13:nonroot` (numeric UID/GID `65532:65532`) with zero shell (`/bin/sh`), zero Python, zero package manager, and no root user.

### Defense-in-Depth Containment

- **Static Go entrypoint (`brain-runner`):** Replaces all shell scripts in both the `seed-home` initContainer (`brain-runner seed-home`) and the main container (`brain-runner run`), handling path-traversal-safe tarball/Secret seeding, stdin redirection to `/dev/null`, and `exec` into `/usr/local/bin/agy`.
- **Locked-down `/app/settings.json`:** Hard-denies all local and web tools (`command(*)`, `read_file(*)`, `write_file(*)`, `read_url(*)`, `execute_url(*)`, `download_url(*)`) and allows only `mcp(sandbox/*)` without `--dangerously-skip-permissions`. Applied both on disk (`~/.gemini/antigravity-cli/settings.json`, overwriting any settings from the OAuth bundle) and via `--settings /app/settings.json`.
- **Eager MCP fallback:** `brain-runner seed-home` sets `~/.gemini/antigravity-cli/mcp` to mode `0500` so `agy` eagerly loads MCP tool definitions without requiring `read_file` access to lazy schema files.
- **No self-update on RO rootfs:** `AGY_CLI_DISABLE_AUTO_UPDATE=true` prevents `agy` from attempting background binary updates on a read-only filesystem.

### Build

Latest release from the official Antigravity CLI manifest (also runs `go test -v ./...` during build):

```bash
docker build -t <your-registry>/agy-brain:latest containers/agy-brain
```

Or pin an exact release URL and SHA-512 checksum for reproducible builds:

```bash
docker build \
  --build-arg AGY_DOWNLOAD_URL="https://storage.googleapis.com/antigravity-public/antigravity-cli/<version>/linux-x64/cli_linux_x64.tar.gz" \
  --build-arg AGY_SHA512="<sha512>" \
  -t <your-registry>/agy-brain:<version> \
  containers/agy-brain
```

### One-Time OAuth Bootstrap (`agy-oauth-bundle`)

Because the Brain container has no D-Bus session, `agy` (`v1.5+`) automatically uses `0600` file-based credential storage. `brain-runner auth` uses Go's standard library only (zero external dependencies) and packs everything written under `$HOME` into `oauth-seed.tar.gz` (making no assumptions about internal credential filenames, while skipping task-specific `mcp_config.json`, `GEMINI.md`, `settings.json`, `mcp/`, and `*.log`) before upserting it into the `agy-oauth-bundle` Kubernetes `Secret`.

#### Recommended: In-Cluster Interactive Pod

Grant a temporary bootstrap `ServiceAccount` minimal `create`/`patch` permissions on `agy-oauth-bundle` in `agent-orchestrator` and run `agy-brain` interactively:

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: agy-oauth-bootstrap
  namespace: agent-orchestrator
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: agy-oauth-bootstrap
  namespace: agent-orchestrator
rules:
  - apiGroups: [""]
    resources: ["secrets"]
    verbs: ["create"]
  - apiGroups: [""]
    resources: ["secrets"]
    resourceNames: ["agy-oauth-bundle"]
    verbs: ["patch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: agy-oauth-bootstrap
  namespace: agent-orchestrator
subjects:
  - kind: ServiceAccount
    name: agy-oauth-bootstrap
    namespace: agent-orchestrator
roleRef:
  kind: Role
  name: agy-oauth-bootstrap
  apiGroup: rbac.authorization.k8s.io
```

Then run a one-shot pod, sign in via the printed OAuth URL, and exit (`Ctrl+D` / `/exit`) — `brain-runner auth` writes `agy-oauth-bundle` directly to the cluster without credentials ever touching your local disk:

```bash
kubectl run agy-oauth-bootstrap -it --rm -n agent-orchestrator \
  --restart=Never \
  --image=ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-brain:latest \
  --overrides='{"spec":{"serviceAccountName":"agy-oauth-bootstrap","securityContext":{"runAsNonRoot":true,"runAsUser":65532,"runAsGroup":65532,"fsGroup":65532,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"agy-oauth-bootstrap","image":"ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-brain:latest","args":["auth"],"stdin":true,"tty":true,"securityContext":{"allowPrivilegeEscalation":false,"readOnlyRootFilesystem":true,"capabilities":{"drop":["ALL"]}},"volumeMounts":[{"name":"agy-home","mountPath":"/home/agy"},{"name":"tmp","mountPath":"/tmp"}]}],"volumes":[{"name":"agy-home","emptyDir":{}},{"name":"tmp","emptyDir":{}}]}}'
```

#### Auth Environment Variables & Local Docker Option

- `OAUTH_SECRET_NAME` (default `agy-oauth-bundle`) — Target Secret name.
- `OAUTH_SECRET_NAMESPACE` (default: in-cluster ServiceAccount namespace, else `agent-orchestrator`) — Target Secret namespace.
- `OAUTH_UPLOAD_TO_K8S` (`auto` default, `true`, or `false`) — `auto` uploads whenever an in-cluster ServiceAccount or `KUBE_API_SERVER` is present, and otherwise leaves OAuth files in `$HOME` (e.g., for local `docker run -it --rm -v "$(pwd)/oauth-tmp:/home/agy" ... auth`).
- `KUBE_API_SERVER`, `KUBE_BEARER_TOKEN`, `KUBE_CA_CERT` (optional), `KUBE_INSECURE_SKIP_TLS_VERIFY` (optional) — Allow `brain-runner auth` to upload directly from a local `docker run` session.

## Hands Container (`containers/agy-hands`)

`agy-hands` runs as non-root UID/GID `1000:1000` on `debian:trixie-slim`, exposing a stateless Streamable HTTP MCP server (`mcp.server.mcpserver.MCPServer`) at `/mcp` on port `8000` alongside a `/healthz` readiness endpoint.

### Exposed MCP Tools & Tooling

- **MCP tools (confined to `WORKSPACE_ROOT`):** `run_command`, `read_file`, `write_file`, `edit_file`, `list_files`, `search_files`.
- **Installed CLI tools:** `git`, `gh`, `kubectl`, `helm`, `jq`, `rg` (`ripgrep`), `openssh-client`, `curl`, `python3.13`.
- **Startup bootstrap:** Configures `git` author/email + `safe.directory`, runs `gh auth setup-git` when `GH_TOKEN`/`GITHUB_TOKEN` is set, and clones `REPO_URL` into `REPO_DIR` before serving `/healthz`.

### Configuration Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `WORKSPACE_ROOT` | `/workspace` | Root directory enforced by file/search/command tools |
| `REPO_DIR` | `/workspace/repo` | Target clone directory and default command working directory |
| `REPO_URL` | *(unset)* | Git repository URL cloned on startup when `.git` is absent |
| `REPO_BRANCH` | *(unset)* | Optional branch/tag passed to `git clone --branch` |
| `GIT_AUTHOR_NAME` | `Antigravity Agent` | Global `git user.name` |
| `GIT_AUTHOR_EMAIL` | `agy-bot@users.noreply.github.com` | Global `git user.email` |
| `MCP_HOST` | `0.0.0.0` | HTTP bind host |
| `MCP_PORT` | `8000` | HTTP listen port |
| `MCP_PATH` | `/mcp` | Streamable HTTP MCP endpoint path |
| `COMMAND_TIMEOUT_SECONDS` | `120` | Maximum timeout per `run_command` invocation |
| `MAX_OUTPUT_BYTES` | `65536` | UTF-8 output truncation limit per tool response |
| `LOG_LEVEL` | `INFO` | Python logging level |

### Build & Local Unit Tests

```bash
docker build -t ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-hands:latest containers/agy-hands
pip install -e "./containers/agy-hands[dev]"
pytest -v containers/agy-hands/tests
```

### `SandboxTemplate` & `SandboxWarmPool` Example

```yaml
apiVersion: extensions.agents.x-k8s.io/v1beta1
kind: SandboxTemplate
metadata:
  name: agy-cluster-dev-template
  namespace: agent-sandboxes
spec:
  podTemplate:
    spec:
      automountServiceAccountToken: false
      containers:
        - name: hands
          image: ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-hands:latest
          envFrom:
            - secretRef:
                name: agy-sandbox-creds # GH_TOKEN
          env:
            - name: REPO_URL
              value: https://github.com/<your-user>/<your-cluster-repo>.git
          ports:
            - containerPort: 8000
              name: mcp
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 2
            periodSeconds: 5
          volumeMounts:
            - name: workspace
              mountPath: /workspace
      volumes:
        - name: workspace
          emptyDir: {}
---
apiVersion: extensions.agents.x-k8s.io/v1beta1
kind: SandboxWarmPool
metadata:
  name: agy-cluster-dev-pool
  namespace: agent-sandboxes
spec:
  replicas: 1
  sandboxTemplateRef:
    name: agy-cluster-dev-template
```

### Using Alternative Hands Containers (e.g., `agent-infra/sandbox`)

Because `agy-brain` communicates with Hands solely over Streamable HTTP MCP (`mcp(sandbox/*)`), you can swap `agy-hands` for another MCP sandbox image such as [`ghcr.io/agent-infra/sandbox`](https://github.com/agent-infra/sandbox) without modifying `agy-brain`:

1. Point the orchestrator to the alternative image's MCP endpoint and workspace path:
   - `SANDBOX_MCP_PORT=8080`
   - `SANDBOX_MCP_PATH=/mcp`
   - `SANDBOX_WORKSPACE_DIR=/home/gem/repo` *(or whichever directory your `SandboxTemplate` clones into)*
2. Account for container-specific differences in `SandboxTemplate`:
   - `agent-infra/sandbox` bundles Chromium, VNC, and VSCode, so it requires `seccompProfile: Unconfined` (or a custom seccomp profile permitting browser sandboxing), higher memory/CPU limits, and a `/dev/shm` `emptyDir` (`medium: Memory`).
   - It does not automatically clone `REPO_URL` or bundle `gh`/`kubectl`/`helm` out of the box—add an `initContainer` to clone your repo and install/mount any extra CLI tools if your workflow needs them.

## Published Images (GHCR)

[`.github/workflows/containers.yml`](.github/workflows/containers.yml) runs Python and Go unit tests and builds/pushes multi-architecture (`linux/amd64`, `linux/arm64`) images to GitHub Container Registry:

- `ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/orchestrator`
- `ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-brain`
- `ghcr.io/b0bby31/k8s-sandbox-antigravity-orchestration/agy-hands`

### Workflow Triggers

- **Push to `main` or `v*` tags:** Runs tests, builds `linux/amd64` + `linux/arm64` images, and pushes tags (`latest`, `main`, semver tags, and `sha-<commit>`) with SBOM and provenance attestations.
- **Pull requests to `main`:** Runs tests and performs a `linux/amd64` build check without pushing.
- **Manual (`workflow_dispatch`):** Rebuilds and pushes both images on demand (useful for picking up a new `agy` CLI release).

> **Note:** New GHCR packages created by GitHub Actions default to private visibility unless changed in GitHub package settings (or pulled via a cluster `imagePullSecret`).
