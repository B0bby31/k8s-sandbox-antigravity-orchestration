"""Kubernetes orchestration logic for pairing Brain and Hands Sandboxes."""

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from k8s_agent_sandbox import SandboxClient
from k8s_agent_sandbox.models import SandboxInClusterConnectionConfig
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config
from kubernetes.client.rest import ApiException
from pydantic import BaseModel

from .config import Settings
from .manifests import (
    SANDBOX_API_GROUP,
    build_brain_sandbox_manifest,
    build_mcp_config,
    build_task_configmap,
    build_task_instruction,
)

logger = logging.getLogger(__name__)


class TaskResult(BaseModel):
    """Outcome of a single orchestrated Brain + Hands task run."""

    task_id: str
    hands_sandbox_id: str
    brain_sandbox_name: str
    phase: str
    logs: str


def load_k8s_config() -> None:
    """Load in-cluster Kubernetes config, falling back to local kubeconfig."""
    try:
        k8s_config.load_incluster_config()
    except k8s_config.ConfigException:
        k8s_config.load_kube_config()


class TaskOrchestrator:
    """Manages per-task Sandbox pairs and ephemeral ConfigMaps."""

    def __init__(
        self,
        settings: Settings,
        *,
        core_v1: k8s_client.CoreV1Api | None = None,
        custom_api: k8s_client.CustomObjectsApi | None = None,
        sandbox_client_factory: Callable[[], SandboxClient] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._sleep = sleep_fn

        if core_v1 is None or custom_api is None:
            load_k8s_config()
        self.core_v1 = core_v1 or k8s_client.CoreV1Api()
        self.custom_api = custom_api or k8s_client.CustomObjectsApi()

        if sandbox_client_factory is not None:
            self._sandbox_client_factory = sandbox_client_factory
        else:
            conn_cfg = SandboxInClusterConnectionConfig(
                server_port=self.settings.sandbox_mcp_port
            )
            self._sandbox_client_factory = lambda: SandboxClient(connection_config=conn_cfg)

    def read_policy(self) -> str:
        """Read the bundled GEMINI.md policy from disk."""
        return self.settings.policy_file.read_text(encoding="utf-8")

    def create_brain_resources(
        self,
        task_id: str,
        hands_sandbox_id: str,
        prompt: str,
        branch_prefix: str,
        timeout_seconds: int,
    ) -> str:
        """Create the per-task ConfigMap and Brain Sandbox CR in the orchestrator namespace."""
        brain_name = f"agy-brain-{task_id}"
        cm_name = f"task-cfg-{task_id}"

        mcp_config = build_mcp_config(
            router_url=self.settings.sandbox_router_url,
            hands_sandbox_id=hands_sandbox_id,
            sandbox_namespace=self.settings.sandbox_namespace,
            sandbox_port=self.settings.sandbox_mcp_port,
            mcp_path=self.settings.sandbox_mcp_path,
        )
        policy_markdown = self.read_policy()
        cm_body = build_task_configmap(cm_name, task_id, mcp_config, policy_markdown)

        self.core_v1.create_namespaced_config_map(
            namespace=self.settings.orchestrator_namespace,
            body=cm_body,
        )

        task_instruction = build_task_instruction(
            prompt,
            branch_prefix,
            task_id,
            workspace_dir=self.settings.sandbox_workspace_dir,
        )
        sandbox_manifest = build_brain_sandbox_manifest(
            settings=self.settings,
            task_id=task_id,
            brain_name=brain_name,
            cm_name=cm_name,
            task_instruction=task_instruction,
            timeout_seconds=timeout_seconds,
        )

        self.custom_api.create_namespaced_custom_object(
            group=SANDBOX_API_GROUP,
            version=self.settings.sandbox_api_version,
            namespace=self.settings.orchestrator_namespace,
            plural="sandboxes",
            body=sandbox_manifest,
        )
        return brain_name

    def _read_pod_logs_with_fallback(self, pod: Any) -> str:
        """Read `agy` logs, falling back to `seed-home` or pod/container status details."""
        pod_name = pod.metadata.name
        namespace = self.settings.orchestrator_namespace

        try:
            return self.core_v1.read_namespaced_pod_log(
                name=pod_name,
                namespace=namespace,
                container="agy",
            )
        except ApiException as exc:
            logger.warning(
                "Could not read 'agy' logs for pod %s (status=%s); trying fallback",
                pod_name,
                exc.status,
            )

        try:
            seed_logs = self.core_v1.read_namespaced_pod_log(
                name=pod_name,
                namespace=namespace,
                container="seed-home",
            )
            return f"[seed-home logs]\n{seed_logs}"
        except ApiException:
            pass

        return self._format_pod_status(pod)

    @staticmethod
    def _format_pod_status(pod: Any) -> str:
        """Format pod phase, reason, and container states when logs are unavailable."""
        status = getattr(pod, "status", None)
        parts = [
            f"phase={getattr(status, 'phase', None)}",
            f"reason={getattr(status, 'reason', None)}",
            f"message={getattr(status, 'message', None)}",
        ]
        for label, statuses in (
            ("initContainer", getattr(status, "init_container_statuses", None) or []),
            ("container", getattr(status, "container_statuses", None) or []),
        ):
            for cs in statuses:
                parts.append(f"{label} {getattr(cs, 'name', '?')}: {getattr(cs, 'state', None)}")
        return " | ".join(parts)

    def wait_for_brain_pod(self, task_id: str, brain_name: str, timeout_seconds: int) -> dict[str, str]:
        """Poll until the Brain pod reaches Succeeded or Failed, then collect its logs."""
        deadline = time.monotonic() + timeout_seconds
        label_selector = f"task-id={task_id},role=brain"

        while time.monotonic() < deadline:
            pods = self.core_v1.list_namespaced_pod(
                namespace=self.settings.orchestrator_namespace,
                label_selector=label_selector,
            ).items
            if pods:
                pod = pods[0]
                phase = getattr(pod.status, "phase", None)
                if phase in ("Succeeded", "Failed"):
                    logs = self._read_pod_logs_with_fallback(pod)
                    return {"phase": phase, "logs": logs}
            self._sleep(self.settings.poll_interval_seconds)

        raise TimeoutError(
            f"Brain sandbox {brain_name} timed out after {timeout_seconds}s"
        )

    def cleanup_brain_resources(self, task_id: str) -> None:
        """Best-effort deletion of the Brain Sandbox CR and per-task ConfigMap."""
        brain_name = f"agy-brain-{task_id}"
        cm_name = f"task-cfg-{task_id}"

        try:
            self.custom_api.delete_namespaced_custom_object(
                group=SANDBOX_API_GROUP,
                version=self.settings.sandbox_api_version,
                namespace=self.settings.orchestrator_namespace,
                plural="sandboxes",
                name=brain_name,
            )
        except ApiException as exc:
            if exc.status != 404:
                logger.warning("Failed deleting Brain Sandbox %s: %s", brain_name, exc)
        except Exception as exc:
            logger.warning("Unexpected error deleting Brain Sandbox %s: %s", brain_name, exc)

        try:
            self.core_v1.delete_namespaced_config_map(
                name=cm_name,
                namespace=self.settings.orchestrator_namespace,
            )
        except ApiException as exc:
            if exc.status != 404:
                logger.warning("Failed deleting ConfigMap %s: %s", cm_name, exc)
        except Exception as exc:
            logger.warning("Unexpected error deleting ConfigMap %s: %s", cm_name, exc)

    def run_task(
        self,
        prompt: str,
        branch_prefix: str = "feat",
        timeout_seconds: int | None = None,
    ) -> TaskResult:
        """Claim a Hands Sandbox, spawn a paired Brain Sandbox, wait, and clean up both."""
        task_id = uuid.uuid4().hex[:8]
        effective_timeout = timeout_seconds or self.settings.task_timeout_seconds
        claim_name = f"agy-hands-{task_id}"
        brain_name = f"agy-brain-{task_id}"

        sbx_client = self._sandbox_client_factory()
        hands = sbx_client.create_sandbox(
            warmpool=self.settings.sandbox_warmpool,
            namespace=self.settings.sandbox_namespace,
            sandbox_ready_timeout=self.settings.sandbox_ready_timeout_seconds,
            claim_name=claim_name,
            shutdown_after_seconds=effective_timeout + self.settings.safety_ttl_buffer_seconds,
        )

        try:
            hands_sandbox_id = hands.sandbox_id
            logger.info(
                "Task %s claimed hands sandbox %s (claim=%s)",
                task_id,
                hands_sandbox_id,
                claim_name,
            )
            brain_name = self.create_brain_resources(
                task_id=task_id,
                hands_sandbox_id=hands_sandbox_id,
                prompt=prompt,
                branch_prefix=branch_prefix,
                timeout_seconds=effective_timeout,
            )
            outcome = self.wait_for_brain_pod(
                task_id=task_id,
                brain_name=brain_name,
                timeout_seconds=effective_timeout,
            )
            return TaskResult(
                task_id=task_id,
                hands_sandbox_id=hands_sandbox_id,
                brain_sandbox_name=brain_name,
                phase=outcome["phase"],
                logs=outcome["logs"],
            )
        finally:
            self.cleanup_brain_resources(task_id)
            try:
                hands.terminate()
            except Exception as exc:
                logger.warning("Failed terminating Hands Sandbox %s: %s", claim_name, exc)
