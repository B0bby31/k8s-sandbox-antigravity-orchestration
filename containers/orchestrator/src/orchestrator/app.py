"""FastAPI application for the Agent Sandbox Orchestrator."""

import asyncio
import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from .config import Settings
from .runner import TaskOrchestrator, TaskResult

BRANCH_PREFIX_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/-]*$")


class TaskRequest(BaseModel):
    """Payload accepted by POST /tasks."""

    prompt: str = Field(min_length=1)
    branch_prefix: str = "feat"
    timeout_seconds: int | None = Field(default=None, ge=30, le=7200)

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("prompt must not be empty or whitespace")
        return value

    @field_validator("branch_prefix")
    @classmethod
    def validate_branch_prefix(cls, value: str) -> str:
        if (
            not BRANCH_PREFIX_RE.fullmatch(value)
            or ".." in value
            or value.endswith("/")
            or "//" in value
        ):
            raise ValueError(
                "branch_prefix must start with an alphanumeric character and "
                "must not contain '..', '//', or a trailing '/'"
            )
        return value


def create_app(
    settings: Settings | None = None,
    orchestrator: TaskOrchestrator | None = None,
) -> FastAPI:
    """Create the FastAPI app with lazy orchestrator initialization."""
    resolved_settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        logging.basicConfig(
            level=getattr(logging, resolved_settings.log_level.upper(), logging.INFO),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        fastapi_app.state.settings = resolved_settings
        fastapi_app.state.orchestrator = orchestrator or TaskOrchestrator(resolved_settings)
        yield

    fastapi_app = FastAPI(title="Agent Sandbox Dispatcher", lifespan=lifespan)
    fastapi_app.state.settings = resolved_settings
    fastapi_app.state.orchestrator = orchestrator

    @fastapi_app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @fastapi_app.get("/readyz")
    def readyz(request: Request) -> dict[str, str]:
        app_settings: Settings = request.app.state.settings
        if not app_settings.policy_file.is_file():
            raise HTTPException(
                status_code=503,
                detail=f"Policy file missing: {app_settings.policy_file}",
            )
        return {"status": "ready"}

    @fastapi_app.post("/tasks", response_model=TaskResult)
    async def create_task(req: TaskRequest, request: Request) -> TaskResult:
        orch: TaskOrchestrator | None = request.app.state.orchestrator
        if orch is None:
            orch = TaskOrchestrator(request.app.state.settings)
            request.app.state.orchestrator = orch

        try:
            result = await asyncio.to_thread(
                orch.run_task,
                req.prompt,
                req.branch_prefix,
                req.timeout_seconds,
            )
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc

        if result.phase != "Succeeded":
            raise HTTPException(status_code=500, detail=result.model_dump())
        return result

    return fastapi_app


app = create_app()
