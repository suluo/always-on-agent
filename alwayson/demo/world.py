"""A tiny simulated production environment for the demo.

The repository and the "observability" are real files: when the agent edits the
retry timeout, the next metrics read reflects it. That causal loop keeps the demo
honest — the agent is not handed a scripted answer.
"""

from __future__ import annotations

import re

from ..config import Settings

PAYMENT_PY = '''"""Checkout retry policy.

Regression context: retry timeout was lowered to 800ms during a traffic
experiment. Under load this causes retry storms and duplicate charge attempts.
"""

SERVICE = "checkout-api"

# Kept deliberately low in the buggy revision.
RETRY_TIMEOUT_MS = {timeout}
RETRY_MAX_ATTEMPTS = 5


def retry_delay_ms(attempt: int) -> int:
    """Exponential backoff capped by RETRY_TIMEOUT_MS."""
    return min(250 * (2 ** max(0, attempt)), RETRY_TIMEOUT_MS)
'''

CHECK_PY = '''"""Regression check for the checkout retry policy (stdlib only)."""
import pathlib
import re
import sys

source = pathlib.Path("src/checkout/payment.py").read_text(encoding="utf-8")
match = re.search(r"RETRY_TIMEOUT_MS = (\\d+)", source)
if not match:
    print("FAIL: RETRY_TIMEOUT_MS not found")
    sys.exit(2)

timeout = int(match.group(1))
if timeout < 2500:
    print(f"FAIL: RETRY_TIMEOUT_MS={timeout}ms < 2500ms; retry storms are reproducible under load")
    sys.exit(1)

print(f"PASS: RETRY_TIMEOUT_MS={timeout}ms >= 2500ms")
'''

PROD_YAML = """# Production configuration — changes require human approval.
service: checkout-api
retry_timeout_ms: {timeout}
retry_max_attempts: 5
replicas: 6
"""

REPO_README = """# checkout-api (demo repository)

A deliberately small service used by the always-on agent demo.

* `src/checkout/payment.py` — retry policy
* `config/prod.yaml` — production configuration (high risk)
* `tests/check.py` — dependency-free regression check

Run the check with:

    python3 tests/check.py
"""


class DemoWorld:
    def __init__(self, settings: Settings, healthy: bool = False, overwrite: bool = True) -> None:
        self.settings = settings
        self.root = settings.workspace
        self.seed(healthy=healthy, overwrite=overwrite)

    def seed(self, healthy: bool = False, overwrite: bool = True) -> None:
        if not overwrite and (self.root / "src" / "checkout" / "payment.py").exists():
            return
        timeout = 2500 if healthy else 800
        files = {
            "README.md": REPO_README,
            "src/checkout/payment.py": PAYMENT_PY.format(timeout=timeout),
            "tests/check.py": CHECK_PY,
            "config/prod.yaml": PROD_YAML.format(timeout=timeout),
        }
        for relative, content in files.items():
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    # ------------------------------------------------------------- observability
    def _read_timeout(self, relative: str, pattern: str) -> int | None:
        return self._read_timeout_at(self.root, relative, pattern)

    def _read_timeout_at(self, root, relative: str, pattern: str) -> int | None:
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except OSError:
            return None
        match = re.search(pattern, text)
        return int(match.group(1)) if match else None

    def metrics_for(self, root):
        """Return a metrics reader bound to a task workspace."""

        def read(service: str) -> str:
            service = (service or "").strip().lower()
            if service not in ("checkout-api", "checkout"):
                return f"observability service={service or 'unknown'}: unknown service; no metrics available"
            code = self._read_timeout_at(root, "src/checkout/payment.py", r"RETRY_TIMEOUT_MS = (\d+)")
            config = self._read_timeout_at(root, "config/prod.yaml", r"retry_timeout_ms:\s*(\d+)")
            healthy = bool(code and config and code >= 2500 and config >= 2500)
            if healthy:
                return (
                    "observability checkout-api: p95=178ms baseline=180ms error_rate=0.1% "
                    "status=healthy（状态=健康） degraded=false"
                )
            return (
                "observability checkout-api: p95=1180ms baseline=180ms error_rate=4.2% "
                f"status=degraded（状态=降级） degraded=true code_timeout_ms={code} prod_timeout_ms={config}"
            )

        return read

    def metrics(self, service: str) -> str:
        service = (service or "").strip().lower()
        if service not in ("checkout-api", "checkout"):
            return f"observability service={service or 'unknown'}: unknown service; no metrics available"
        code = self._read_timeout("src/checkout/payment.py", r"RETRY_TIMEOUT_MS = (\d+)")
        config = self._read_timeout("config/prod.yaml", r"retry_timeout_ms:\s*(\d+)")
        healthy = bool(code and config and code >= 2500 and config >= 2500)
        if healthy:
            return (
                "observability checkout-api: p95=178ms baseline=180ms error_rate=0.1% "
                "status=healthy（状态=健康） degraded=false"
            )
        return (
            "observability checkout-api: p95=1180ms baseline=180ms error_rate=4.2% "
            f"status=degraded（状态=降级） degraded=true code_timeout_ms={code} prod_timeout_ms={config}"
        )

    def describe(self) -> list[str]:
        code = self._read_timeout("src/checkout/payment.py", r"RETRY_TIMEOUT_MS = (\d+)")
        config = self._read_timeout("config/prod.yaml", r"retry_timeout_ms:\s*(\d+)")
        return [
            f"仓库: {self.root}",
            f"代码 retry_timeout={code}ms · 生产配置 retry_timeout={config}ms",
            "观测: checkout-api p95=1180ms / error=4.2% (未修复时)",
        ] if code and code < 2500 else [
            f"仓库: {self.root}",
            f"代码 retry_timeout={code}ms · 生产配置 retry_timeout={config}ms",
            "观测: checkout-api p95=178ms / error=0.1% (健康)",
        ]
