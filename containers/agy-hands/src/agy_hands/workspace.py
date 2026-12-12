"""Workspace-confined file, search, and shell execution tools."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import HandsSettings


class WorkspaceError(ValueError):
    """Raised when a tool path or argument violates workspace confinement."""


def resolve_workspace_path(workspace_root: Path, raw_path: str) -> Path:
    """Resolve a path relative to workspace_root and reject any traversal outside it."""
    root = workspace_root.resolve()
    candidate = Path(raw_path) if raw_path else Path(".")
    joined = candidate if candidate.is_absolute() else (root / candidate)
    resolved = joined.resolve(strict=False)

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise WorkspaceError(
            f"Path {raw_path!r} resolves outside workspace root {str(root)!r}"
        ) from exc
    return resolved


def truncate_output(text: str, max_bytes: int) -> str:
    """Truncate text to at most max_bytes UTF-8 bytes without splitting multibyte chars."""
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text
    suffix = "\n...[truncated]"
    suffix_bytes = len(suffix.encode("utf-8"))
    budget = max(0, max_bytes - suffix_bytes)
    clipped = encoded[:budget].decode("utf-8", errors="ignore")
    return clipped + suffix


class WorkspaceTools:
    """Sandboxed execution and filesystem operations exposed via MCP."""

    def __init__(self, settings: HandsSettings) -> None:
        self.settings = settings
        self.settings.workspace_root.mkdir(parents=True, exist_ok=True)

    def _default_cwd(self) -> Path:
        if self.settings.repo_dir.exists():
            return self.settings.repo_dir.resolve()
        return self.settings.workspace_root.resolve()

    def run_command(
        self,
        command: str,
        cwd: str = "",
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Run a shell command inside the workspace and return stdout/stderr/exit code."""
        if not command.strip():
            raise WorkspaceError("command must not be empty")

        work_dir = (
            resolve_workspace_path(self.settings.workspace_root, cwd)
            if cwd
            else self._default_cwd()
        )
        if not work_dir.is_dir():
            raise WorkspaceError(f"Working directory does not exist: {work_dir}")

        effective_timeout = self.settings.command_timeout_seconds
        if timeout_seconds is not None:
            effective_timeout = max(1, min(timeout_seconds, self.settings.command_timeout_seconds))

        try:
            proc = subprocess.run(
                ["/bin/bash", "-lc", command],
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                check=False,
            )
            return {
                "exit_code": proc.returncode,
                "stdout": truncate_output(proc.stdout, self.settings.max_output_bytes),
                "stderr": truncate_output(proc.stderr, self.settings.max_output_bytes),
                "timed_out": False,
            }
        except subprocess.TimeoutExpired as exc:
            stdout_raw = exc.stdout or ""
            stderr_raw = exc.stderr or ""
            if isinstance(stdout_raw, bytes):
                stdout_raw = stdout_raw.decode("utf-8", errors="replace")
            if isinstance(stderr_raw, bytes):
                stderr_raw = stderr_raw.decode("utf-8", errors="replace")
            return {
                "exit_code": -1,
                "stdout": truncate_output(stdout_raw, self.settings.max_output_bytes),
                "stderr": truncate_output(
                    stderr_raw or f"Command timed out after {effective_timeout}s",
                    self.settings.max_output_bytes,
                ),
                "timed_out": True,
            }

    def read_file(
        self,
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> str:
        """Read a UTF-8 text file inside the workspace with optional 1-based line range."""
        if start_line < 1:
            raise WorkspaceError("start_line must be >= 1")
        if end_line is not None and end_line < start_line:
            raise WorkspaceError("end_line must be >= start_line")

        target = resolve_workspace_path(self.settings.workspace_root, path)
        if not target.is_file():
            raise WorkspaceError(f"File not found: {path}")

        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        upper = end_line if end_line is not None else len(lines)
        selected = [
            f"{idx}: {line}"
            for idx, line in enumerate(lines[start_line - 1 : upper], start=start_line)
        ]
        return truncate_output("\n".join(selected), self.settings.max_output_bytes)

    def write_file(self, path: str, content: str) -> str:
        """Create or overwrite a file inside the workspace."""
        target = resolve_workspace_path(self.settings.workspace_root, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        rel = target.relative_to(self.settings.workspace_root.resolve()).as_posix()
        return f"Wrote {len(content.encode('utf-8'))} bytes to {rel}"

    def edit_file(self, path: str, target: str, replacement: str) -> str:
        """Replace exact occurrences of target with replacement in a workspace file."""
        if not target:
            raise WorkspaceError("target must not be empty")

        file_path = resolve_workspace_path(self.settings.workspace_root, path)
        if not file_path.is_file():
            raise WorkspaceError(f"File not found: {path}")

        original = file_path.read_text(encoding="utf-8")
        count = original.count(target)
        if count == 0:
            raise WorkspaceError(f"Target substring not found in {path}")

        updated = original.replace(target, replacement)
        file_path.write_text(updated, encoding="utf-8")
        rel = file_path.relative_to(self.settings.workspace_root.resolve()).as_posix()
        return f"Replaced {count} occurrence(s) in {rel}"

    def list_files(self, path: str = "", max_depth: int = 4) -> list[str]:
        """List files under a workspace directory up to max_depth, skipping .git."""
        if max_depth < 1:
            raise WorkspaceError("max_depth must be >= 1")

        base = resolve_workspace_path(self.settings.workspace_root, path)
        if not base.is_dir():
            raise WorkspaceError(f"Directory not found: {path or '.'}")

        root = self.settings.workspace_root.resolve()
        results: list[str] = []

        for current_root, dirnames, filenames in os.walk(base):
            current_path = Path(current_root)
            depth = len(current_path.relative_to(base).parts)
            dirnames[:] = sorted(d for d in dirnames if d != ".git")
            if depth >= max_depth - 1:
                dirnames[:] = []

            for fname in sorted(filenames):
                rel = (current_path / fname).relative_to(root).as_posix()
                results.append(rel)
                if len(results) >= 500:
                    return results

        return sorted(results)

    def search_files(self, pattern: str, path: str = "") -> str:
        """Search files inside the workspace for a regex pattern, skipping .git."""
        if not pattern:
            raise WorkspaceError("pattern must not be empty")

        base = resolve_workspace_path(self.settings.workspace_root, path)
        if not base.exists():
            raise WorkspaceError(f"Search path not found: {path or '.'}")

        rg_bin = shutil.which("rg")
        if rg_bin:
            proc = subprocess.run(
                [rg_bin, "--line-number", "--no-heading", "--glob", "!.git", pattern, str(base)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode in (0, 1):
                return truncate_output(proc.stdout.strip(), self.settings.max_output_bytes)
            raise WorkspaceError(proc.stderr.strip() or f"rg failed with code {proc.returncode}")

        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise WorkspaceError(f"Invalid regex pattern: {exc}") from exc

        root = self.settings.workspace_root.resolve()
        matches: list[str] = []

        candidates = [base] if base.is_file() else []
        if base.is_dir():
            for cur_root, dirnames, filenames in os.walk(base):
                dirnames[:] = sorted(d for d in dirnames if d != ".git")
                for fname in sorted(filenames):
                    candidates.append(Path(cur_root) / fname)

        for file_path in candidates:
            try:
                text = file_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            rel = file_path.relative_to(root).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                if compiled.search(line):
                    matches.append(f"{rel}:{lineno}:{line}")

        return truncate_output("\n".join(matches), self.settings.max_output_bytes)
