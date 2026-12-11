"""Unit tests for agy_hands.bootstrap."""

from pathlib import Path

from agy_hands.bootstrap import bootstrap_workspace
from agy_hands.config import HandsSettings


def test_bootstrap_configures_git_gh_and_clones_repo(tmp_path: Path):
    ws = tmp_path / "workspace"
    repo_dir = ws / "repo"
    settings = HandsSettings(
        workspace_root=ws,
        repo_dir=repo_dir,
        repo_url="https://github.com/example/cluster.git",
        repo_branch="main",
        git_author_name="Bot",
        git_author_email="bot@example.com",
    )

    calls: list[list[str]] = []

    def fake_runner(cmd, **_kwargs):
        calls.append(cmd)

    bootstrap_workspace(settings, env={"GH_TOKEN": "ghp_123"}, runner=fake_runner)

    assert ["git", "config", "--global", "user.name", "Bot"] in calls
    assert ["git", "config", "--global", "user.email", "bot@example.com"] in calls
    assert ["git", "config", "--global", "--add", "safe.directory", "*"] in calls
    assert ["gh", "auth", "setup-git"] in calls
    assert [
        "git",
        "clone",
        "--branch",
        "main",
        "https://github.com/example/cluster.git",
        str(repo_dir),
    ] in calls


def test_bootstrap_skips_gh_and_existing_clone(tmp_path: Path):
    ws = tmp_path / "workspace"
    repo_dir = ws / "repo"
    (repo_dir / ".git").mkdir(parents=True)

    settings = HandsSettings(
        workspace_root=ws,
        repo_dir=repo_dir,
        repo_url="https://github.com/example/cluster.git",
    )

    calls: list[list[str]] = []

    def fake_runner(cmd, **_kwargs):
        calls.append(cmd)

    bootstrap_workspace(settings, env={}, runner=fake_runner)

    assert ["gh", "auth", "setup-git"] not in calls
    assert not any(c[:2] == ["git", "clone"] for c in calls)
