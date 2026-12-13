"""Unit tests for orchestrator.app FastAPI endpoints."""

from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from orchestrator.app import create_app
from orchestrator.config import Settings
from orchestrator.runner import TaskResult


def _make_settings(tmp_path: Path, create_policy: bool = True) -> Settings:
    policy_path = tmp_path / "GEMINI.md"
    if create_policy:
        policy_path.write_text("# Policy\n", encoding="utf-8")
    return Settings(policy_file=policy_path)


def test_healthz_and_readyz_ok(tmp_path: Path):
    settings = _make_settings(tmp_path, create_policy=True)
    orch = MagicMock()
    app = create_app(settings=settings, orchestrator=orch)

    with TestClient(app) as client:
        resp_health = client.get("/healthz")
        assert resp_health.status_code == 200
        assert resp_health.json() == {"status": "ok"}

        resp_ready = client.get("/readyz")
        assert resp_ready.status_code == 200
        assert resp_ready.json() == {"status": "ready"}


def test_readyz_returns_503_when_policy_missing(tmp_path: Path):
    settings = _make_settings(tmp_path, create_policy=False)
    orch = MagicMock()
    app = create_app(settings=settings, orchestrator=orch)

    with TestClient(app) as client:
        resp = client.get("/readyz")
        assert resp.status_code == 503


def test_create_task_returns_200_on_succeeded(tmp_path: Path):
    settings = _make_settings(tmp_path)
    orch = MagicMock()
    orch.run_task.return_value = TaskResult(
        task_id="a1b2c3d4",
        hands_sandbox_id="hands-abc",
        brain_job_name="agy-brain-a1b2c3d4",
        phase="Succeeded",
        logs="Opened PR #12",
    )
    app = create_app(settings=settings, orchestrator=orch)

    with TestClient(app) as client:
        resp = client.post(
            "/tasks",
            json={"prompt": "Enable TLS on ingress", "branch_prefix": "feat/k8s"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["task_id"] == "a1b2c3d4"
        assert body["brain_job_name"] == "agy-brain-a1b2c3d4"
        assert body["phase"] == "Succeeded"
        orch.run_task.assert_called_once_with("Enable TLS on ingress", "feat/k8s", None)


def test_create_task_returns_500_on_failed_phase(tmp_path: Path):
    settings = _make_settings(tmp_path)
    orch = MagicMock()
    orch.run_task.return_value = TaskResult(
        task_id="deadbeef",
        hands_sandbox_id="hands-xyz",
        brain_job_name="agy-brain-deadbeef",
        phase="Failed",
        logs="agy error",
    )
    app = create_app(settings=settings, orchestrator=orch)

    with TestClient(app) as client:
        resp = client.post("/tasks", json={"prompt": "Break something"})
        assert resp.status_code == 500
        assert resp.json()["detail"]["phase"] == "Failed"


def test_create_task_returns_504_on_timeout(tmp_path: Path):
    settings = _make_settings(tmp_path)
    orch = MagicMock()
    orch.run_task.side_effect = TimeoutError("Brain job agy-brain-1 timed out")
    app = create_app(settings=settings, orchestrator=orch)

    with TestClient(app) as client:
        resp = client.post("/tasks", json={"prompt": "Slow task", "timeout_seconds": 60})
        assert resp.status_code == 504
        assert "timed out" in resp.json()["detail"]


def test_create_task_validation_errors(tmp_path: Path):
    settings = _make_settings(tmp_path)
    orch = MagicMock()
    app = create_app(settings=settings, orchestrator=orch)

    with TestClient(app) as client:
        assert client.post("/tasks", json={"prompt": "   "}).status_code == 422
        assert client.post("/tasks", json={"prompt": "ok", "branch_prefix": "../evil"}).status_code == 422
        assert client.post("/tasks", json={"prompt": "ok", "branch_prefix": "/leading"}).status_code == 422
        assert client.post("/tasks", json={"prompt": "ok", "branch_prefix": "trailing/"}).status_code == 422
        assert client.post("/tasks", json={"prompt": "ok", "timeout_seconds": 5}).status_code == 422
