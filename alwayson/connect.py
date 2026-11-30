"""Import the current DeepSeek connection from the local DeepSeek Harness (DSH).

DSH's Desktop profile signs in through the DeepSeek account and stores a grant in
``$DSH_HOME/.credentials.yaml``. Inference uses the DeepSeek Messages API:

    POST https://api.deepseek.com/anthropic/v1/messages
    x-dsh-auth-token: <local grant>
    anthropic-version: 2023-06-01

``alwayson connect`` reads the current profile's model and that local grant and
writes them to a git-ignored ``.env`` file. It never prints the credential.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

DSH_RECORD = "deepseek-account-platform/default"
DEFAULT_BASE = "https://api.deepseek.com/anthropic"
DEFAULT_MODEL = "deepseek-flash"

MANAGED_KEYS = (
    "AOA_LLM",
    "AOA_BASE_URL",
    "AOA_MODEL",
    "AOA_API_KEY",
    "AOA_AUTH_HEADER",
    "AOA_USER_ID",
    "AOA_USER_AGENT",
)


@dataclass
class DSHConnection:
    home: Path
    profile: str
    provider: str
    model: str
    base_url: str
    token: str = field(repr=False)
    user_id: str = field(repr=False, default="")
    issuer: str = ""

    def public(self) -> dict:
        return {
            "dsh_home": str(self.home),
            "profile": self.profile,
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "credential": "present",
            "credential_length": len(self.token),
            "issuer": self.issuer,
            "user_id": "present" if self.user_id else "missing",
        }


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _block_value(text: str, record: str, key: str) -> str | None:
    """Read one indented key inside a top-level YAML record without a YAML dep."""
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if re.match(rf"^\s*{re.escape(record)}:\s*$", line):
            start = index
            break
    if start is None:
        return None
    base_indent = len(lines[start]) - len(lines[start].lstrip())
    for line in lines[start + 1 :]:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base_indent:
            break
        match = re.match(rf"^\s*{re.escape(key)}:\s*(.+?)\s*$", line)
        if match:
            return _unquote(match.group(1))
    return None


def read_credentials(home: Path) -> tuple[str | None, str]:
    path = home / ".credentials.yaml"
    if not path.is_file():
        return None, ""
    text = path.read_text(encoding="utf-8")
    token = _block_value(text, DSH_RECORD, "token")
    issuer = _block_value(text, DSH_RECORD, "issuer") or ""
    return token, issuer


def read_profile_model(home: Path, profile: str) -> tuple[str, str]:
    patch = home / "profiles" / profile / "cordis.patch.yml"
    provider, model = "deepseek-account", DEFAULT_MODEL
    if patch.is_file():
        lines = patch.read_text(encoding="utf-8").splitlines()
        in_block = False
        for line in lines:
            if re.match(r"^\s*-\s*id:\s*agent-default-model\s*$", line):
                in_block = True
                continue
            if in_block and re.match(r"^\s*-\s*id:", line):
                break
            if in_block:
                match = re.match(r"^\s*provider:\s*(\S+)", line)
                if match:
                    provider = _unquote(match.group(1))
                match = re.match(r"^\s*model:\s*(\S+)", line)
                if match:
                    model = _unquote(match.group(1))
    return provider, model


def _dsh_base_url(home: Path) -> str:
    env_file = home / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("DEEPSEEK_BASE_URL="):
                value = line.split("=", 1)[1].strip().strip("\"'")
                if value:
                    return value
    return ""


def read_dsh_connection() -> DSHConnection:
    home = Path(os.environ.get("DSH_HOME", "~/.dsh")).expanduser()
    profile = os.environ.get("DSH_PROFILE", "desktop")
    provider, model = read_profile_model(home, profile)
    token, issuer = read_credentials(home)
    if not token:
        raise RuntimeError(
            f"没有在 {home / '.credentials.yaml'} 找到 DeepSeek 账号凭据。"
            "请先在 DeepSeek Harness 里登录，或改用 AOA_API_KEY。"
        )
    anonymous = home / ".anonymous-user-id"
    user_id = anonymous.read_text(encoding="utf-8").strip() if anonymous.is_file() else ""
    base_url = (
        os.environ.get("DEEPSEEK_BASE_URL", "").strip()
        or _dsh_base_url(home)
        or DEFAULT_BASE
    )
    return DSHConnection(
        home=home,
        profile=profile,
        provider=provider,
        model=model,
        base_url=base_url,
        token=token,
        user_id=user_id,
        issuer=issuer,
    )


def env_values(connection: DSHConnection) -> dict[str, str]:
    return {
        "AOA_LLM": "deepseek-messages",
        "AOA_BASE_URL": connection.base_url,
        "AOA_MODEL": connection.model,
        "AOA_API_KEY": connection.token,
        "AOA_AUTH_HEADER": "x-dsh-auth-token",
        "AOA_USER_ID": connection.user_id,
        "AOA_USER_AGENT": "deepseek-harness/0.2.2-rc.5 (+https://github.com/deepseek-ai/deepseek-harness)",
    }


def _quote_env(value: str) -> str:
    if not value or any(ch in value for ch in " #\t\n\"'\\"):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def write_env(path: Path, values: dict[str, str]) -> Path:
    existing: list[str] = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            key = line.split("=", 1)[0].strip()
            if key in MANAGED_KEYS:
                continue
            existing.append(line)
    while existing and not existing[-1].strip():
        existing.pop()
    lines = [
        "# Generated by `alwayson connect --from-dsh`; do not commit.",
        "# This file contains a local DSH credential. Keep mode 0600.",
        "",
        *existing,
        "",
        *(f"{key}={_quote_env(value)}" for key, value in values.items()),
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path
