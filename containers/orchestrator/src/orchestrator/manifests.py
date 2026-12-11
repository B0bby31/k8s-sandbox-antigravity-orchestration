"""Builders for per-task ConfigMaps, MCP configs, and Brain Sandbox manifests."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from kubernetes import client as k8s_client

from .config import Settings

SANDBOX_API_GROUP = "agents.x-k8s.io"
MANAGED_BY_LABEL = "agent-orchestrator"
BRAIN_RUNNER_BIN = "/usr/local/bin/brain-runner"


def build_mcp_config(
    router_url: str,
    hands_sandbox_id: str,
    sandbox_namespace: str,
    sandbox_port: int,
    mcp_path: str = "/mcp",
) -> dict[str, Any]:
    """Build the isolated MCP client configuration targeting a single Hands Sandbox."""
    normalized_path = mcp_path if mcp_path.startswith("/") else f"/{mcp_path}"
    return {
        "mcpServers": {
            "sandbox": {
                "serverUrl": f"{router_url.rstrip('/')}{normalized_path}",
                "headers": {
                    "X-Sandbox-ID": hands_sandbox_id,
                    "X-Sandbox-Namespace": sandbox_namespace,
                    "X-Sandbox-Port": str(sandbox_port),
                },
            }
        }
    }


def build_task_instruction(
    prompt: str,
    branch_prefix: str,
    task_id: str,
    workspace_dir: str = "/workspace/repo",
) -> str:
    """Build the task prompt passed to the Brain Sandbox agent."""
    return (
        f"Using ONLY the 'sandbox' MCP tools on {workspace_dir}: "
        f"1) pull latest main, 2) create branch {branch_prefix}/{task_id}, "
        f"3) implement: {prompt}, 4) validate manifests offline "
        "(e.g. kubectl --dry-run=client / kustomize / helm), "
        "5) commit, push, and open a Pull Request with `gh pr create`."
    )


def build_task_configmap(
    cm_name: str,
    task_id: str,
    mcp_config: dict[str, Any],
    policy_markdown: str,
) -> k8s_client.V1ConfigMap:
    """Build an ephemeral ConfigMap carrying mcp_config.json and GEMINI.md."""
    return k8s_client.V1ConfigMap(
        metadata=k8s_client.V1ObjectMeta(
            name=cm_name,
            labels={
                "task-id": task_id,
                "app.kubernetes.io/managed-by": MANAGED_BY_LABEL,
            },
        ),
        data={
            "mcp_config.json": json.dumps(mcp_config, indent=2),
            "GEMINI.md": policy_markdown,
        },
    )


def build_brain_sandbox_manifest(
    settings: Settings,
    task_id: str,
    brain_name: str,
    cm_name: str,
    task_instruction: str,
    timeout_seconds: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a restricted PSS-compliant Sandbox CR for the ephemeral Brain pod."""
    current_time = now or datetime.now(UTC)
    shutdown_time = current_time + timedelta(
        seconds=timeout_seconds + settings.safety_ttl_buffer_seconds
    )
    shutdown_time_str = shutdown_time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    pod_labels = {
        "task-id": task_id,
        "role": "brain",
        "app.kubernetes.io/managed-by": MANAGED_BY_LABEL,
    }
    container_security_context = {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }

    agy_env = [
        {"name": "HOME", "value": "/home/agy"},
        {"name": "TASK_PROMPT", "value": task_instruction},
        {"name": "AGY_PRINT_TIMEOUT", "value": f"{timeout_seconds}s"},
    ]
    if settings.brain_model:
        agy_env.append({"name": "AGY_MODEL", "value": settings.brain_model})
    if settings.brain_effort:
        agy_env.append({"name": "AGY_EFFORT", "value": settings.brain_effort})
    if settings.brain_output_format:
        agy_env.append({"name": "AGY_OUTPUT_FORMAT", "value": settings.brain_output_format})

    return {
        "apiVersion": f"{SANDBOX_API_GROUP}/{settings.sandbox_api_version}",
        "kind": "Sandbox",
        "metadata": {
            "name": brain_name,
            "namespace": settings.orchestrator_namespace,
            "labels": pod_labels,
        },
        "spec": {
            "failedPodPolicy": "Retain",
            "service": False,
            "shutdownPolicy": "Delete",
            "shutdownTime": shutdown_time_str,
            "podTemplate": {
                "metadata": {
                    "labels": pod_labels,
                },
                "spec": {
                    "automountServiceAccountToken": False,
                    "restartPolicy": "Never",
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": settings.brain_run_as_user,
                        "runAsGroup": settings.brain_run_as_group,
                        "fsGroup": settings.brain_run_as_group,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "initContainers": [
                        {
                            "name": "seed-home",
                            "image": settings.brain_image,
                            "command": [BRAIN_RUNNER_BIN, "seed-home"],
                            "env": [{"name": "HOME", "value": "/home/agy"}],
                            "securityContext": container_security_context,
                            "volumeMounts": [
                                {"name": "agy-home", "mountPath": "/home/agy"},
                                {"name": "oauth-seed", "mountPath": "/oauth-seed", "readOnly": True},
                                {"name": "task-cfg", "mountPath": "/task-cfg", "readOnly": True},
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "containers": [
                        {
                            "name": "agy",
                            "image": settings.brain_image,
                            "env": agy_env,
                            "command": [BRAIN_RUNNER_BIN, "run"],
                            "securityContext": container_security_context,
                            "volumeMounts": [
                                {"name": "agy-home", "mountPath": "/home/agy"},
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "agy-home", "emptyDir": {}},
                        {"name": "tmp", "emptyDir": {}},
                        {"name": "oauth-seed", "secret": {"secretName": settings.oauth_secret_name}},
                        {"name": "task-cfg", "configMap": {"name": cm_name}},
                    ],
                },
            },
        },
    }
