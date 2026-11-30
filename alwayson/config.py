"""Runtime configuration, read from environment variables with sane defaults."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """Load KEY=VALUE lines from .env without adding a dependency."""
    file = Path(path)
    if not file.is_file():
        return
    for raw in file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _default_base_url() -> str:
    explicit = os.environ.get("AOA_BASE_URL")
    if explicit:
        return explicit
    kind = (os.environ.get("AOA_LLM") or "mock").lower()
    if kind in ("deepseek-messages", "deepseek-account", "messages", "dsh"):
        return "https://api.deepseek.com/anthropic"
    if kind == "deepseek":
        return "https://api.deepseek.com/v1"
    return "https://api.openai.com/v1"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    # Where durable state lives. Everything (SQLite, workspace, logs) is under
    # one directory so the demo can be inspected or deleted atomically.
    home: Path = field(default_factory=lambda: Path(os.environ.get("AOA_HOME", ".alwayson")))
    # LLM backend:
    #   mock              — deterministic offline simulator (default)
    #   deepseek-messages — DeepSeek official Messages API (also DSH account grants)
    #   deepseek          — any OpenAI-compatible endpoint (DeepSeek API key or gateway)
    #   openai            — OpenAI-compatible endpoint
    llm: str = field(default_factory=lambda: os.environ.get("AOA_LLM", "mock"))
    model: str = field(default_factory=lambda: os.environ.get("AOA_MODEL", "deepseek-chat"))
    api_key: str = field(default_factory=lambda: os.environ.get("AOA_API_KEY", os.environ.get("DEEPSEEK_API_KEY", "")))
    base_url: str = field(default_factory=lambda: _default_base_url())
    # Non-Bearer credential headers: DeepSeek account grants use x-dsh-auth-token.
    auth_header: str = field(default_factory=lambda: os.environ.get("AOA_AUTH_HEADER", ""))
    user_id: str = field(default_factory=lambda: os.environ.get("AOA_USER_ID", ""))
    user_agent: str = field(
        default_factory=lambda: os.environ.get(
            "AOA_USER_AGENT",
            "deepseek-harness/0.2.2-rc.5 (+https://github.com/deepseek-ai/deepseek-harness)",
        )
    )
    max_tokens: int = field(default_factory=lambda: _env_int("AOA_MAX_TOKENS", 4096))
    # Inbox value budget: drop/digest/wake before paying for a model call.
    inbox_debounce: float = field(default_factory=lambda: _env_float("AOA_INBOX_DEBOUNCE", 0.5))
    inbox_wake: float = field(default_factory=lambda: _env_float("AOA_INBOX_WAKE", 0.5))
    inbox_drop: float = field(default_factory=lambda: _env_float("AOA_INBOX_DROP", 0.2))
    digest_interval: float = field(default_factory=lambda: _env_float("AOA_DIGEST_INTERVAL", 15.0))
    # Demo time compression. Timers and simulated model latency are divided by
    # this factor; wall-clock timestamps stay honest.
    speed: float = field(default_factory=lambda: max(0.1, _env_float("AOA_SPEED", 1.0)))
    max_steps: int = field(default_factory=lambda: _env_int("AOA_MAX_STEPS", 14))
    router_batch: int = field(default_factory=lambda: _env_int("AOA_ROUTER_BATCH", 8))
    workers: int = field(default_factory=lambda: _env_int("AOA_WORKERS", 4))
    token_budget: int = field(default_factory=lambda: _env_int("AOA_TOKEN_BUDGET", 7000))
    # Watchdog thresholds (in *real* seconds after speed scaling).
    stale_seconds: float = field(default_factory=lambda: _env_float("AOA_STALE_SECONDS", 90.0))
    watchdog_interval: float = field(default_factory=lambda: _env_float("AOA_WATCHDOG_INTERVAL", 0.5))
    stall_seconds: float = field(default_factory=lambda: _env_float("AOA_STALL_SECONDS", 45.0))
    approval_ttl: float = field(default_factory=lambda: _env_float("AOA_APPROVAL_TTL", 3600.0))
    chaos: str = field(default_factory=lambda: os.environ.get("AOA_CHAOS", ""))
    quiet: bool = field(default_factory=lambda: os.environ.get("AOA_QUIET", "") == "1")
    host: str = field(default_factory=lambda: os.environ.get("AOA_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("AOA_PORT", 8765))

    def __post_init__(self) -> None:
        self.home = Path(self.home).expanduser().resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "logs").mkdir(exist_ok=True)

    @property
    def db_path(self) -> Path:
        return self.home / "alwayson.sqlite"

    @property
    def workspace(self) -> Path:
        """The agent's execution environment (a normal directory on this machine)."""
        path = self.home / "workspace"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def approvals_path(self) -> Path:
        return self.home / "approvals.jsonl"

    def scaled(self, seconds: float) -> float:
        """Convert 'agent time' to wall-clock seconds for a demo."""
        return max(0.02, float(seconds) / max(0.1, self.speed))

    def sleep(self, seconds: float) -> None:
        time.sleep(self.scaled(seconds))

    @property
    def mock_latency(self) -> float:
        return self.scaled(0.12)

    @property
    def stale_after(self) -> float:
        return max(0.3, self.scaled(self.stale_seconds))

    @property
    def watchdog_every(self) -> float:
        return max(0.1, self.scaled(self.watchdog_interval))

    def describe(self) -> dict:
        return {
            "llm": self.llm,
            "model": self.model if self.llm != "mock" else "mock-simulator",
            "speed": self.speed,
            "auth": self.auth_header or ("bearer" if self.llm != "mock" else "-"),
            "home": str(self.home),
            "workspace": str(self.workspace),
        }
