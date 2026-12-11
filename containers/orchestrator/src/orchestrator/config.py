"""Runtime configuration loaded from environment variables."""

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the FastAPI Agent Sandbox Dispatcher."""

    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
    )

    orchestrator_namespace: str = "agent-orchestrator"
    sandbox_namespace: str = "agent-sandboxes"
    sandbox_warmpool: str = "agy-cluster-dev-pool"
    sandbox_router_url: str = "http://sandbox-router.agent-sandbox-system.svc.cluster.local:8080"
    sandbox_mcp_port: int = Field(default=8000, ge=1, le=65535)
    sandbox_mcp_path: str = "/mcp"
    sandbox_workspace_dir: str = "/workspace/repo"
    sandbox_api_version: str = "v1beta1"

    brain_image: str = "agy-brain:latest"
    brain_model: str | None = None
    brain_effort: str | None = None
    brain_output_format: str | None = None
    oauth_secret_name: str = "agy-oauth-bundle"
    policy_file: Path = Path("/app/policies/GEMINI.md")

    task_timeout_seconds: int = Field(default=900, ge=30, le=7200)
    sandbox_ready_timeout_seconds: int = Field(default=180, ge=10, le=1800)
    poll_interval_seconds: float = Field(default=3.0, gt=0)
    safety_ttl_buffer_seconds: int = Field(default=300, ge=0)

    brain_run_as_user: int = Field(default=65532, ge=1)
    brain_run_as_group: int = Field(default=65532, ge=1)
    log_level: str = "INFO"

    @field_validator("sandbox_router_url")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("sandbox_mcp_path")
    @classmethod
    def ensure_leading_slash(cls, value: str) -> str:
        stripped = value.strip() or "/mcp"
        return stripped if stripped.startswith("/") else f"/{stripped}"
