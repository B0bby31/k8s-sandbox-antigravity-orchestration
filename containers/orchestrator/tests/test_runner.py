"""Unit tests for orchestrator.runner."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from kubernetes.client.rest import ApiException

from orchestrator.config import Settings
from orchestrator.runner import TaskOrchestrator


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    policy_path = tmp_path / "GEMINI.md"
    policy_path.write_text("# Policy\nUse sandbox MCP only.\n", encoding="utf-8")
    defaults = {
        "policy_file": policy_path,
        "poll_interval_seconds": 0.01,
        "task_timeout_seconds": 60,
        "safety_ttl_buffer_seconds": 120,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _make_pod(name: str, phase: str, reason: str | None = None, message: str | None = None):
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name),
        status=SimpleNamespace(
            phase=phase,
            reason=reason,
            message=message,
            init_container_statuses=[],
            container_statuses=[],
        ),
    )


def test_run_task_happy_path_uses_hands_sandbox_id_and_cleans_up(tmp_path: Path):
    settings = _make_settings(tmp_path)
    core_v1 = MagicMock()
    batch_v1 = MagicMock()
    hands = MagicMock()
    hands.sandbox_id = "warm-pool-pod-xyz"

    sbx_client = MagicMock()
    sbx_client.create_sandbox.return_value = hands

    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("agy-brain-pod-1", "Succeeded")]
    )
    core_v1.read_namespaced_pod_log.return_value = "PR opened successfully"

    orch = TaskOrchestrator(
        settings,
        core_v1=core_v1,
        batch_v1=batch_v1,
        sandbox_client_factory=lambda: sbx_client,
        sleep_fn=lambda _: None,
    )

    result = orch.run_task("Add readiness probe", branch_prefix="chore")

    assert result.phase == "Succeeded"
    assert result.logs == "PR opened successfully"
    assert result.hands_sandbox_id == "warm-pool-pod-xyz"
    assert result.brain_job_name == f"agy-brain-{result.task_id}"

    # Verify WarmPool claim included safety TTL
    sbx_client.create_sandbox.assert_called_once()
    claim_kwargs = sbx_client.create_sandbox.call_args.kwargs
    assert claim_kwargs["warmpool"] == settings.sandbox_warmpool
    assert claim_kwargs["namespace"] == settings.sandbox_namespace
    assert claim_kwargs["shutdown_after_seconds"] == 180

    # Verify ConfigMap got hands.sandbox_id (not claim_name) and bundled GEMINI.md
    cm_body = core_v1.create_namespaced_config_map.call_args.kwargs["body"]
    mcp_json = json.loads(cm_body.data["mcp_config.json"])
    assert mcp_json["mcpServers"]["sandbox"]["headers"]["X-Sandbox-ID"] == "warm-pool-pod-xyz"
    assert cm_body.data["GEMINI.md"] == "# Policy\nUse sandbox MCP only.\n"

    # Verify Brain Job was created in orchestrator namespace
    batch_v1.create_namespaced_job.assert_called_once()
    job_kwargs = batch_v1.create_namespaced_job.call_args.kwargs
    assert job_kwargs["namespace"] == settings.orchestrator_namespace
    assert job_kwargs["body"]["apiVersion"] == "batch/v1"
    assert job_kwargs["body"]["kind"] == "Job"

    # Verify cleanup deleted Brain Job (with Background propagation), ConfigMap, and terminated Hands claim
    batch_v1.delete_namespaced_job.assert_called_once_with(
        name=f"agy-brain-{result.task_id}",
        namespace=settings.orchestrator_namespace,
        propagation_policy="Background",
    )
    core_v1.delete_namespaced_config_map.assert_called_once()
    hands.terminate.assert_called_once()


def test_run_task_failed_pod_reads_agy_logs(tmp_path: Path):
    settings = _make_settings(tmp_path)
    core_v1 = MagicMock()
    batch_v1 = MagicMock()
    hands = MagicMock(sandbox_id="hands-2")
    sbx_client = MagicMock()
    sbx_client.create_sandbox.return_value = hands

    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("agy-brain-pod-2", "Failed")]
    )
    core_v1.read_namespaced_pod_log.return_value = "agy exited with error"

    orch = TaskOrchestrator(
        settings,
        core_v1=core_v1,
        batch_v1=batch_v1,
        sandbox_client_factory=lambda: sbx_client,
        sleep_fn=lambda _: None,
    )

    result = orch.run_task("Fix deployment")
    assert result.phase == "Failed"
    assert result.logs == "agy exited with error"
    hands.terminate.assert_called_once()


def test_run_task_failed_init_container_falls_back_to_seed_home_logs(tmp_path: Path):
    settings = _make_settings(tmp_path)
    core_v1 = MagicMock()
    batch_v1 = MagicMock()
    hands = MagicMock(sandbox_id="hands-3")
    sbx_client = MagicMock()
    sbx_client.create_sandbox.return_value = hands

    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("agy-brain-pod-3", "Failed")]
    )
    core_v1.read_namespaced_pod_log.side_effect = [
        ApiException(status=400, reason="container agy not started"),
        "tar: invalid archive",
    ]

    orch = TaskOrchestrator(
        settings,
        core_v1=core_v1,
        batch_v1=batch_v1,
        sandbox_client_factory=lambda: sbx_client,
        sleep_fn=lambda _: None,
    )

    result = orch.run_task("Fix deployment")
    assert result.phase == "Failed"
    assert "[seed-home logs]" in result.logs
    assert "tar: invalid archive" in result.logs
    hands.terminate.assert_called_once()


def test_run_task_timeout_raises_and_cleans_up(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    core_v1 = MagicMock()
    batch_v1 = MagicMock()
    hands = MagicMock(sandbox_id="hands-4")
    sbx_client = MagicMock()
    sbx_client.create_sandbox.return_value = hands

    core_v1.list_namespaced_pod.return_value = SimpleNamespace(items=[])

    # Advance monotonic clock across loop iterations to trigger timeout deterministically
    ticks = iter([0.0, 0.0, 100.0])
    monkeypatch.setattr("orchestrator.runner.time.monotonic", lambda: next(ticks))

    orch = TaskOrchestrator(
        settings,
        core_v1=core_v1,
        batch_v1=batch_v1,
        sandbox_client_factory=lambda: sbx_client,
        sleep_fn=lambda _: None,
    )

    with pytest.raises(TimeoutError, match="timed out"):
        orch.run_task("Long task", timeout_seconds=30)

    batch_v1.delete_namespaced_job.assert_called_once()
    core_v1.delete_namespaced_config_map.assert_called_once()
    hands.terminate.assert_called_once()


def test_run_task_cleans_up_when_create_job_fails(tmp_path: Path):
    settings = _make_settings(tmp_path)
    core_v1 = MagicMock()
    batch_v1 = MagicMock()
    hands = MagicMock(sandbox_id="hands-5")
    sbx_client = MagicMock()
    sbx_client.create_sandbox.return_value = hands

    batch_v1.create_namespaced_job.side_effect = ApiException(status=403, reason="Forbidden")

    orch = TaskOrchestrator(
        settings,
        core_v1=core_v1,
        batch_v1=batch_v1,
        sandbox_client_factory=lambda: sbx_client,
        sleep_fn=lambda _: None,
    )

    with pytest.raises(ApiException):
        orch.run_task("Fail Job creation")

    core_v1.delete_namespaced_config_map.assert_called_once()
    batch_v1.delete_namespaced_job.assert_called_once()
    hands.terminate.assert_called_once()


def test_cleanup_ignores_404_not_found(tmp_path: Path):
    settings = _make_settings(tmp_path)
    core_v1 = MagicMock()
    batch_v1 = MagicMock()
    batch_v1.delete_namespaced_job.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.delete_namespaced_config_map.side_effect = ApiException(status=404, reason="Not Found")

    orch = TaskOrchestrator(
        settings,
        core_v1=core_v1,
        batch_v1=batch_v1,
        sandbox_client_factory=MagicMock(),
        sleep_fn=lambda _: None,
    )

    # Should not raise
    orch.cleanup_brain_resources("deadbeef")
