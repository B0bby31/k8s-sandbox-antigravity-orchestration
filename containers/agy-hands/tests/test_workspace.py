"""Unit tests for agy_hands.workspace."""

import os
from pathlib import Path

import pytest

from agy_hands.config import HandsSettings
from agy_hands.workspace import WorkspaceError, WorkspaceTools, resolve_workspace_path


def _make_tools(tmp_path: Path, **overrides) -> WorkspaceTools:
    ws = tmp_path / "workspace"
    repo = ws / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    defaults = {
        "workspace_root": ws,
        "repo_dir": repo,
        "command_timeout_seconds": 5,
        "max_output_bytes": 4096,
    }
    defaults.update(overrides)
    return WorkspaceTools(HandsSettings(**defaults))


def test_resolve_workspace_path_rejects_traversal_and_escaping_symlinks(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    with pytest.raises(WorkspaceError):
        resolve_workspace_path(ws, "../secret.txt")

    with pytest.raises(WorkspaceError):
        resolve_workspace_path(ws, "/etc/passwd")

    link = ws / "escape-link"
    link.symlink_to(outside)
    with pytest.raises(WorkspaceError):
        resolve_workspace_path(ws, "escape-link")


def test_write_read_and_edit_file(tmp_path: Path):
    tools = _make_tools(tmp_path)

    write_msg = tools.write_file("repo/app.yaml", "kind: Deployment\nreplicas: 1\nreplicas: 1\n")
    assert "repo/app.yaml" in write_msg

    read_full = tools.read_file("repo/app.yaml")
    assert "1: kind: Deployment" in read_full
    assert "2: replicas: 1" in read_full

    read_slice = tools.read_file("repo/app.yaml", start_line=2, end_line=2)
    assert read_slice == "2: replicas: 1"

    edit_msg = tools.edit_file("repo/app.yaml", "replicas: 1", "replicas: 2")
    assert "Replaced 2 occurrence(s)" in edit_msg
    assert "replicas: 2" in tools.read_file("repo/app.yaml")

    with pytest.raises(WorkspaceError):
        tools.edit_file("repo/app.yaml", "not-present", "x")


def test_list_files_skips_git_and_respects_max_depth(tmp_path: Path):
    tools = _make_tools(tmp_path)
    (tools.settings.repo_dir / ".git").mkdir()
    (tools.settings.repo_dir / ".git" / "config").write_text("x", encoding="utf-8")
    tools.write_file("repo/a.yaml", "a")
    tools.write_file("repo/sub/b.yaml", "b")
    tools.write_file("repo/sub/deep/c.yaml", "c")

    listed_shallow = tools.list_files("repo", max_depth=1)
    assert listed_shallow == ["repo/a.yaml"]

    listed_all = tools.list_files("repo", max_depth=4)
    assert listed_all == ["repo/a.yaml", "repo/sub/b.yaml", "repo/sub/deep/c.yaml"]


def test_search_files_finds_matches_and_skips_git(tmp_path: Path):
    tools = _make_tools(tmp_path)
    (tools.settings.repo_dir / ".git").mkdir()
    (tools.settings.repo_dir / ".git" / "HEAD").write_text("needle-in-git", encoding="utf-8")
    tools.write_file("repo/deploy.yaml", "image: nginx\nname: needle\n")

    out = tools.search_files("needle")
    assert "deploy.yaml" in out
    assert "needle-in-git" not in out


def test_run_command_capture_timeout_and_truncation(tmp_path: Path):
    tools = _make_tools(tmp_path, max_output_bytes=1024, command_timeout_seconds=10)

    res = tools.run_command("printf 'hello'; printf 'err' >&2")
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert res["stdout"] == "hello"
    assert res["stderr"] == "err"

    big = tools.run_command("python3 -c \"print('x' * 2000)\"")
    assert big["exit_code"] == 0
    assert big["stdout"].endswith("...[truncated]")
    assert len(big["stdout"].encode("utf-8")) <= 1024

    timed = tools.run_command("sleep 3", timeout_seconds=1)
    assert timed["timed_out"] is True
    assert timed["exit_code"] == -1


def test_run_command_preserves_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    custom_bin = tmp_path / "custom-bin"
    custom_bin.mkdir()
    monkeypatch.setenv("PATH", f"{custom_bin}:{os.environ.get('PATH', '')}")

    tools = _make_tools(tmp_path)
    res = tools.run_command('printf "%s" "$PATH"')
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert str(custom_bin) in res["stdout"].split(":")
