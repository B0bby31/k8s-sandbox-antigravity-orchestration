"""Unit tests for orchestrator.manifests."""

import json
from datetime import UTC, datetime

from orchestrator.config import Settings
from orchestrator.manifests import (
    build_brain_sandbox_manifest,
    build_mcp_config,
    build_task_configmap,
    build_task_instruction,
)


def test_build_mcp_config_strips_trailing_slash_and_sets_headers():
    cfg = build_mcp_config(
        router_url="http://sandbox-router.agent-sandbox-system.svc.cluster.local:8080/",
        hands_sandbox_id="warm-pool-abc123",
        sandbox_namespace="agent-sandboxes",
        sandbox_port=8000,
    )

    sandbox_cfg = cfg["mcpServers"]["sandbox"]
    assert sandbox_cfg["serverUrl"] == (
        "http://sandbox-router.agent-sandbox-system.svc.cluster.local:8080/mcp"
    )
    assert sandbox_cfg["headers"] == {
        "X-Sandbox-ID": "warm-pool-abc123",
        "X-Sandbox-Namespace": "agent-sandboxes",
        "X-Sandbox-Port": "8000",
    }


def test_build_mcp_config_and_instruction_support_alternative_hands():
    settings = Settings(
        sandbox_mcp_port=8080,
        sandbox_mcp_path="/v1/mcp",
        sandbox_workspace_dir="/home/gem/repo",
    )
    cfg = build_mcp_config(
        router_url=settings.sandbox_router_url,
        hands_sandbox_id="aio-sandbox-1",
        sandbox_namespace=settings.sandbox_namespace,
        sandbox_port=settings.sandbox_mcp_port,
        mcp_path=settings.sandbox_mcp_path,
    )
    assert cfg["mcpServers"]["sandbox"]["serverUrl"].endswith("/v1/mcp")
    assert cfg["mcpServers"]["sandbox"]["headers"]["X-Sandbox-Port"] == "8080"

    instruction = build_task_instruction(
        "Update deployment",
        "feat",
        "abcd1234",
        workspace_dir=settings.sandbox_workspace_dir,
    )
    assert "/home/gem/repo" in instruction


def test_build_task_configmap_contains_mcp_config_and_policy():
    mcp_cfg = build_mcp_config("http://router:8080", "hands-1", "agent-sandboxes", 8000)
    cm = build_task_configmap(
        cm_name="task-cfg-1234abcd",
        task_id="1234abcd",
        mcp_config=mcp_cfg,
        policy_markdown="# Policy\nUse MCP only.\n",
    )

    assert cm.metadata.name == "task-cfg-1234abcd"
    assert cm.metadata.labels["task-id"] == "1234abcd"
    assert cm.metadata.labels["app.kubernetes.io/managed-by"] == "agent-orchestrator"
    assert json.loads(cm.data["mcp_config.json"]) == mcp_cfg
    assert cm.data["GEMINI.md"] == "# Policy\nUse MCP only.\n"


def test_build_brain_sandbox_manifest_v1beta1_and_restricted_pss():
    settings = Settings()
    fixed_now = datetime(2026, 12, 11, 15, 0, 0, tzinfo=UTC)
    instruction = build_task_instruction("Add liveness probe", "feat", "1234abcd")

    manifest = build_brain_sandbox_manifest(
        settings=settings,
        task_id="1234abcd",
        brain_name="agy-brain-1234abcd",
        cm_name="task-cfg-1234abcd",
        task_instruction=instruction,
        timeout_seconds=900,
        now=fixed_now,
    )

    assert manifest["apiVersion"] == "agents.x-k8s.io/v1beta1"
    assert manifest["kind"] == "Sandbox"
    assert manifest["metadata"]["name"] == "agy-brain-1234abcd"
    assert manifest["metadata"]["namespace"] == "agent-orchestrator"

    spec = manifest["spec"]
    assert spec["failedPodPolicy"] == "Retain"
    assert spec["service"] is False
    assert spec["shutdownPolicy"] == "Delete"
    assert spec["shutdownTime"] == "2026-12-11T15:20:00Z"

    pod_tmpl = spec["podTemplate"]
    assert pod_tmpl["metadata"]["labels"] == {
        "task-id": "1234abcd",
        "role": "brain",
        "app.kubernetes.io/managed-by": "agent-orchestrator",
    }

    pod_spec = pod_tmpl["spec"]
    assert pod_spec["automountServiceAccountToken"] is False
    assert pod_spec["restartPolicy"] == "Never"
    assert pod_spec["securityContext"] == {
        "runAsNonRoot": True,
        "runAsUser": 65532,
        "runAsGroup": 65532,
        "fsGroup": 65532,
        "seccompProfile": {"type": "RuntimeDefault"},
    }

    init_c = pod_spec["initContainers"][0]
    assert init_c["name"] == "seed-home"
    assert init_c["command"] == ["/usr/local/bin/brain-runner", "seed-home"]
    assert "args" not in init_c
    assert init_c["env"] == [{"name": "HOME", "value": "/home/agy"}]
    assert init_c["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }

    main_c = pod_spec["containers"][0]
    assert main_c["name"] == "agy"
    assert main_c["command"] == ["/usr/local/bin/brain-runner", "run"]
    assert "args" not in main_c
    assert main_c["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert main_c["env"] == [
        {"name": "HOME", "value": "/home/agy"},
        {"name": "TASK_PROMPT", "value": instruction},
        {"name": "AGY_PRINT_TIMEOUT", "value": "900s"},
    ]

    manifest_str = json.dumps(manifest)
    assert "/bin/sh" not in manifest_str
    assert "--dangerously-skip-permissions" not in manifest_str

    volume_names = {v["name"] for v in pod_spec["volumes"]}
    assert volume_names == {"agy-home", "tmp", "oauth-seed", "task-cfg"}
    main_mounts = {m["name"]: m["mountPath"] for m in main_c["volumeMounts"]}
    assert main_mounts == {"agy-home": "/home/agy", "tmp": "/tmp"}


def test_build_brain_sandbox_manifest_includes_optional_agy_env():
    settings = Settings(
        brain_model="gemini-4-neon-high",
        brain_effort="high",
        brain_output_format="json",
    )
    manifest = build_brain_sandbox_manifest(
        settings=settings,
        task_id="efgh5678",
        brain_name="agy-brain-efgh5678",
        cm_name="task-cfg-efgh5678",
        task_instruction="Check manifests",
        timeout_seconds=120,
    )
    main_c = manifest["spec"]["podTemplate"]["spec"]["containers"][0]
    assert main_c["env"] == [
        {"name": "HOME", "value": "/home/agy"},
        {"name": "TASK_PROMPT", "value": "Check manifests"},
        {"name": "AGY_PRINT_TIMEOUT", "value": "120s"},
        {"name": "AGY_MODEL", "value": "gemini-4-neon-high"},
        {"name": "AGY_EFFORT", "value": "high"},
        {"name": "AGY_OUTPUT_FORMAT", "value": "json"},
    ]


def test_build_brain_sandbox_manifest_respects_custom_api_version():
    settings = Settings(sandbox_api_version="v1alpha1")
    manifest = build_brain_sandbox_manifest(
        settings=settings,
        task_id="abcd1234",
        brain_name="agy-brain-abcd1234",
        cm_name="task-cfg-abcd1234",
        task_instruction="Do work",
        timeout_seconds=60,
    )
    assert manifest["apiVersion"] == "agents.x-k8s.io/v1alpha1"
