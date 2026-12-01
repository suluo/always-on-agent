"""Per-task workspace leases.

DeepSeek's Executor gets one directory per Ticket. The demo keeps the base
workspace as a seed and copies it into a task directory on first use, so two
concurrent Workers cannot edit the same files.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .sandbox import Sandbox

_IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", ".venv", "node_modules", ".alwayson", ".mypy_cache", "tasks"
)


class WorkspaceManager:
    def __init__(self, base: Path) -> None:
        self.base = Path(base).resolve()
        self.base.mkdir(parents=True, exist_ok=True)
        self.tasks_root = self.base / "tasks"
        self.tasks_root.mkdir(parents=True, exist_ok=True)

    def path_for(self, task_id: str) -> Path:
        safe = "".join(ch for ch in str(task_id) if ch.isalnum() or ch in ("-", "_")) or "task"
        return self.tasks_root / safe

    def for_task(self, task_id: str) -> Sandbox:
        target = self.path_for(task_id)
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            # Copy only the seed tree. The tasks directory itself is excluded.
            for child in self.base.iterdir():
                if child.name == "tasks":
                    continue
                dest = target / child.name
                if child.is_dir():
                    shutil.copytree(child, dest, ignore=_IGNORE, dirs_exist_ok=True)
                elif child.is_file():
                    shutil.copy2(child, dest)
        return Sandbox(target)

    def base_sandbox(self) -> Sandbox:
        return Sandbox(self.base)
