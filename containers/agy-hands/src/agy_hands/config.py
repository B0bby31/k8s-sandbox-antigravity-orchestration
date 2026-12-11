"""Runtime configuration for the agy-hands MCP execution container."""

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class HandsSettings(BaseSettings):
    """Configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
    )

    workspace_root: Path = Path("/workspace")
    repo_dir: Path = Path("/workspace/repo")
    repo_url: str | None = None
    repo_branch: str | None = None

    git_author_name: str = "Antigravity Agent"
    git_author_email: str = "agy-bot@users.noreply.github.com"

    mcp_host: str = "0.0.0.0"
    mcp_port: int = Field(default=8000, ge=1, le=65535)
    mcp_path: str = "/mcp"

    command_timeout_seconds: int = Field(default=120, ge=1, le=1800)
    max_output_bytes: int = Field(default=65536, ge=1024, le=1048576)
    log_level: str = "INFO"

    @field_validator("mcp_path")
    @classmethod
    def ensure_leading_slash(cls, value: str) -> str:
        stripped = value.strip() or "/mcp"
        return stripped if stripped.startswith("/") else f"/{stripped}"
