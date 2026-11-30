"""Console output with a stable, screen-reader-friendly timeline format."""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime
from typing import TextIO


class Style:
    RESET = "\033[0m"
    DIM = "\033[2m"
    BOLD = "\033[1m"
    CYAN = "\033[36m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"


COMPONENTS = {
    "EVENT": Style.CYAN,
    "FILTER": Style.DIM,
    "INBOX": Style.CYAN,
    "DIGEST": Style.GREEN,
    "ROUTER": Style.MAGENTA,
    "WORKER": Style.BLUE,
    "TOOL": Style.DIM,
    "TIMER": Style.CYAN,
    "APPROVAL": Style.YELLOW,
    "OUTBOX": Style.GREEN,
    "WATCHDOG": Style.RED,
    "HUMAN": Style.BOLD,
    "METRIC": Style.GREEN,
    "NOTE": Style.DIM,
}


class Console:
    """Thread-safe line printer.

    ``alwayson demo`` sets a coloured stream; ``alwayson serve`` and tests use a
    plain one. Messages are prefixed with wall-clock time and a component tag.
    """

    def __init__(self, stream: TextIO | None = None, color: bool | None = None, quiet: bool = False) -> None:
        self.stream = stream or sys.stdout
        if color is None:
            color = bool(getattr(self.stream, "isatty", lambda: False)()) and os.environ.get("NO_COLOR") is None
        self.color = color
        self.quiet = quiet
        self._lock = threading.Lock()

    def _paint(self, text: str, code: str) -> str:
        return f"{code}{text}{Style.RESET}" if self.color else text

    def log(self, component: str, message: str, detail: str | None = None) -> None:
        if self.quiet:
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        tag = f"{component:<9}"
        line = f"{self._paint(ts, Style.DIM)} │ {self._paint(tag, COMPONENTS.get(component, ''))} │ {message}"
        with self._lock:
            print(line, file=self.stream, flush=True)
            if detail:
                for extra in str(detail).splitlines():
                    print(f"{' ' * 12} │ {' ' * 9} │ {self._paint(extra, Style.DIM)}", file=self.stream, flush=True)

    def banner(self, title: str, lines: list[str]) -> None:
        if self.quiet:
            return
        width = 78
        with self._lock:
            print("", file=self.stream, flush=True)
            print(self._paint("═" * width, Style.DIM), file=self.stream, flush=True)
            print(self._paint("  " + title, Style.BOLD), file=self.stream, flush=True)
            print(self._paint("═" * width, Style.DIM), file=self.stream, flush=True)
            for line in lines:
                print(self._paint("  " + line, Style.DIM), file=self.stream, flush=True)
            print("", file=self.stream, flush=True)

    def raw(self, text: str = "") -> None:
        if self.quiet:
            return
        with self._lock:
            print(text, file=self.stream, flush=True)
