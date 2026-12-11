"""Workspace startup bootstrap for Git identity, gh auth, and repo cloning."""

import logging
import os
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

from .config import HandsSettings

logger = logging.getLogger(__name__)


def bootstrap_workspace(
    settings: HandsSettings,
    *,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> None:
    """Configure git/gh and clone REPO_URL into REPO_DIR if not already present."""
    environ = env if env is not None else os.environ
    settings.workspace_root.mkdir(parents=True, exist_ok=True)

    runner(
        ["git", "config", "--global", "user.name", settings.git_author_name],
        check=True,
    )
    runner(
        ["git", "config", "--global", "user.email", settings.git_author_email],
        check=True,
    )
    runner(
        ["git", "config", "--global", "--add", "safe.directory", "*"],
        check=True,
    )

    if environ.get("GH_TOKEN") or environ.get("GITHUB_TOKEN"):
        logger.info("Configuring git credential helper via gh auth setup-git")
        runner(["gh", "auth", "setup-git"], check=True)

    if settings.repo_url:
        git_dir = settings.repo_dir / ".git"
        if git_dir.exists():
            logger.info("Repository already cloned at %s", settings.repo_dir)
            return

        settings.repo_dir.parent.mkdir(parents=True, exist_ok=True)
        clone_cmd = ["git", "clone"]
        if settings.repo_branch:
            clone_cmd.extend(["--branch", settings.repo_branch])
        clone_cmd.extend([settings.repo_url, str(settings.repo_dir)])

        logger.info("Cloning %s into %s", settings.repo_url, settings.repo_dir)
        runner(clone_cmd, check=True)
