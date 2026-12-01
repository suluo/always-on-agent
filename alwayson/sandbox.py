"""The execution environment ("hands").

A ``Sandbox`` is a directory jail: the agent can read/write files and run shell
commands inside it, never above it. The runtime is decoupled from this class, so
a demo can run it locally today and a remote daemon tomorrow without touching the
agent loop.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", ".alwayson", ".mypy_cache"}
MAX_READ_BYTES = 400_000

BLOCKED_SHELL = [
    r"\brm\s+-rf\s+/(?!\w)",
    r"\bsudo\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bcurl\b[^\n|]*\|\s*(ba)?sh",
    r"\bwget\b[^\n|]*\|\s*(ba)?sh",
    r"\bchmod\s+777\s+/",
]


class SandboxError(RuntimeError):
    pass


@dataclass
class ShellResult:
    exit_code: int
    output: str


class Sandbox:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------- paths
    def resolve(self, path: str) -> Path:
        candidate = (self.root / (path or ".")).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise SandboxError(f"path escapes the workspace: {path}")
        return candidate

    def relative(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self.root))
        except ValueError:
            return str(path)

    # ------------------------------------------------------------------- files
    def write_text(self, path: str, content: str) -> Path:
        target = self.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def read_text(self, path: str, max_bytes: int = MAX_READ_BYTES) -> str:
        target = self.resolve(path)
        if not target.is_file():
            raise SandboxError(f"file not found: {path}")
        data = target.read_bytes()
        if len(data) > max_bytes:
            raise SandboxError(
                f"file is too large ({len(data)} bytes); use search_code or read_artifact"
            )
        return data.decode("utf-8", "replace")

    def list_files(self, directory: str = ".", limit: int = 200) -> list[str]:
        base = self.resolve(directory)
        if not base.exists():
            raise SandboxError(f"directory not found: {directory}")
        rows: list[str] = []
        for current, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                full = Path(current) / name
                rows.append(self.relative(full))
                if len(rows) >= limit:
                    return rows
        return rows

    def search(self, pattern: str, glob: str | None = None, limit: int = 20) -> list[str]:
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise SandboxError(f"invalid regular expression: {exc}") from exc
        matches: list[str] = []
        for current, dirs, files in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in files:
                if glob and not fnmatch.fnmatch(name, glob):
                    continue
                full = Path(current) / name
                try:
                    if full.stat().st_size > 300_000:
                        continue
                    text = full.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "\x00" in text[:1000]:
                    continue
                for lineno, line in enumerate(text.splitlines(), 1):
                    if regex.search(line):
                        matches.append(f"{self.relative(full)}:{lineno}: {line.strip()[:240]}")
                        if len(matches) >= limit:
                            return matches
        return matches

    # ------------------------------------------------------------------- shell
    def shell(self, command: str, timeout_s: float = 20.0) -> ShellResult:
        for pattern in BLOCKED_SHELL:
            if re.search(pattern, command):
                raise SandboxError(f"command blocked by sandbox policy: /{pattern}/")
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                env={
                    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                    "HOME": str(self.root),
                    "LANG": "C.UTF-8",
                    "PYTHONIOENCODING": "utf-8",
                },
            )
        except subprocess.TimeoutExpired as exc:
            raise SandboxError(f"command timed out after {timeout_s:.0f}s: {command}") from exc
        output = (proc.stdout or "") + (proc.stderr or "")
        return ShellResult(proc.returncode, output.strip() or "(no output)")

    def snapshot(self) -> dict[str, str]:
        """Content hash per file, useful for progress checks and tests."""
        import hashlib

        result: dict[str, str] = {}
        for current, dirs, files in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in files:
                full = Path(current) / name
                try:
                    result[self.relative(full)] = hashlib.sha1(full.read_bytes()).hexdigest()
                except OSError:
                    continue
        return result
