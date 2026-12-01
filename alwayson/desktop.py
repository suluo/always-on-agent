"""Local desktop watching: macOS notifications, confirmation dialogs and events.

This is the "always-on" part that watches the machine itself:

* new top-level files in watched folders (metadata only — names, sizes, mtimes);
* low disk space and low battery, throttled so a persistent condition is not
  announced every minute.

Alerts use native macOS notifications. Decisions use a native dialog with
「确认 / 取消」; the dialog result is fed back into the existing Deferred Tool
Call flow, so the agent wakes up exactly as it does for any other approval.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .console import Console
from .outbox import ConsoleChannel
from .store import Store
from .util import clip, uj

# Installers/scripts deserve an explicit human decision, never silent automation.
DANGEROUS_EXT = {
    ".pkg", ".dmg", ".app", ".command", ".sh", ".bash", ".zsh", ".terminal",
    ".workflow", ".action", ".jar",
}
IGNORE_NAMES = {".DS_Store", "Icon\r", ".localized", "Thumbs.db"}
IGNORE_SUFFIXES = (
    ".crdownload", ".download", ".part", ".partial", ".tmp", ".temp", ".filepart",
)
IGNORE_PREFIXES = ("~$", ".~")


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


# --------------------------------------------------------------------- popups
# Every desktop alert is explicitly branded: title "Always-on Agent" and a
# 【ALWAYS-ON】 marker in the body. This is the difference between our window and
# a system dialog, especially when macOS shows the Script Editor icon.
APPROVAL_ALERT = '''
on run argv
  set titleText to item 1 of argv
  set bodyText to item 2 of argv
  set waitSeconds to item 3 of argv as integer
  beep 2
  try
    if waitSeconds <= 0 then
      set answer to display alert titleText message bodyText as warning buttons {"取消", "确认"} default button "确认"
      return button returned of answer
    else
      set answer to display alert titleText message bodyText as warning buttons {"取消", "确认"} default button "确认" giving up after waitSeconds
      if gave up of answer then
        return "timeout"
      end if
      return button returned of answer
    end if
  on error number -128
    return "canceled"
  end try
end run
'''

INFO_ALERT = '''
on run argv
  set titleText to item 1 of argv
  set bodyText to item 2 of argv
  set waitSeconds to item 3 of argv as integer
  beep 1
  try
    if waitSeconds <= 0 then
      display alert titleText message bodyText as informational buttons {"知道了"} default button "知道了"
    else
      display alert titleText message bodyText as informational buttons {"知道了"} default button "知道了" giving up after waitSeconds
    end if
  on error number -128
  end try
  return "ack"
end run
'''

NOTIFY_SCRIPT = '''
on run argv
  set bodyText to item 1 of argv
  set titleText to item 2 of argv
  display notification bodyText with title titleText subtitle "ALWAYS-ON · 本机看护" sound name "Glass"
end run
'''


def _run_osascript(script: str, *args: str, timeout: float | None = 30.0) -> str:
    command = ["osascript"]
    for line in script.strip().splitlines():
        command += ["-e", line]
    command += ["--", *args]
    proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "osascript failed").strip()[:300])
    return proc.stdout.strip()


def mac_dialog(question: str, title: str = "Always-on Agent", timeout_s: int = 1800) -> str | None:
    """Return '确认', '取消', 'timeout', or None when the UI is unavailable.

    ``timeout_s <= 0`` waits until the user clicks (no auto-dismiss).
    """
    try:
        return _run_osascript(
            APPROVAL_ALERT,
            clip(question, 1400),
            clip(title, 80),
            str(max(0, int(timeout_s))),
            timeout=None if timeout_s <= 0 else timeout_s + 20,
        )
    except Exception:
        return None


def mac_info_alert(body: str, title: str = "Always-on Agent", timeout_s: int = 1800) -> bool:
    try:
        _run_osascript(
            INFO_ALERT,
            clip(body, 1400),
            clip(title, 80),
            str(max(0, int(timeout_s))),
            timeout=None if timeout_s <= 0 else timeout_s + 20,
        )
        return True
    except Exception:
        return False


def mac_notify(body: str, title: str = "Always-on Agent") -> bool:
    try:
        _run_osascript(NOTIFY_SCRIPT, clip(body, 500), title, timeout=10)
        return True
    except Exception:
        return False


class DesktopChannel:
    """Outbox channel: terminal + branded macOS alerts; approvals become dialogs."""

    def __init__(
        self,
        store: Store,
        console: Console,
        *,
        popups: bool = True,
        popup_timeout: int = 1800,
        alerts: bool = True,
        dialog_fn: Callable[[str, str, int], str | None] = mac_dialog,
        alert_fn: Callable[[str, str, int], bool] = mac_info_alert,
        notify_fn: Callable[[str, str], bool] = mac_notify,
    ) -> None:
        self.store = store
        self.console = console
        self.console_channel = ConsoleChannel(console)
        self.popups = popups
        self.popup_timeout = popup_timeout
        self.alerts = alerts
        self.dialog_fn = dialog_fn
        self.alert_fn = alert_fn
        self.notify_fn = notify_fn
        self.port = 8766
        self.runtime = None  # set by the watch service after Runtime construction
        self._warned = False

    @staticmethod
    def _window_seconds(timeout: int) -> str:
        if timeout <= 0:
            return "直到手动关闭"
        if timeout % 60 == 0:
            return f"默认停留 {timeout // 60} 分钟"
        return f"默认停留 {timeout} 秒"

    def send(self, message: dict) -> None:
        self.console_channel.send(message)
        if message["msg_kind"] == "approval_card":
            self._handle_approval(message)
            return
        if not self.popups:
            return
        if message["msg_kind"] == "digest":
            ok = self.notify_fn(
                f"【ALWAYS-ON】收件箱摘要\n{message['text']}",
                "Always-on Agent · 收件箱摘要",
            )
            if not ok and not self._warned:
                self._warned = True
                self.console.log("NOTE", "macOS 通知不可用；摘要只显示在终端和面板。")
            return
        body = (
            "【ALWAYS-ON】本机提醒\n\n"
            f"{message['text']}\n\n"
            "—— 来自 Always-on Agent 本机看护，不是系统弹窗"
        )
        ok = (
            self.alert_fn(body, "Always-on Agent", self.popup_timeout)
            if self.alerts
            else self.notify_fn(message["text"], "Always-on Agent")
        )
        if not ok and not self._warned:
            self._warned = True
            self.console.log("NOTE", "macOS 弹窗/通知不可用；提醒只显示在终端和面板。检查系统通知权限。")

    def _handle_approval(self, message: dict) -> None:
        approval = self.store.pending_approval_for_session(message.get("session_id") or "")
        if not approval:
            return
        args = uj(approval.get("args"), {}) or {}
        question = str(args.get("question") or approval.get("reason") or message["text"])
        detail = str(args.get("detail") or "").strip()
        body = (
            "【ALWAYS-ON】需要你确认\n\n"
            f"{question}\n"
            + (f"\n{detail}\n" if detail else "")
            + f"\n审批单：{approval['id']} · {self._window_seconds(self.popup_timeout)}\n"
            "—— 来自 Always-on Agent 本机看护，不是系统弹窗"
        )
        if not self.popups:
            self.console.log(
                "APPROVAL",
                f"弹窗已关闭；请在 http://127.0.0.1:{self.port}/ 或 CLI 处理 {approval['id']}",
            )
            return
        result = self.dialog_fn(body, "Always-on Agent", self.popup_timeout)
        if result is None:
            if not self._warned:
                self._warned = True
                self.console.log(
                    "APPROVAL",
                    f"无法显示 Always-on 弹窗；审批 {approval['id']} 仍待处理（可用面板/CLI）。",
                )
            return
        approved = result == "确认"
        note = {"timeout": "弹窗超时，视为取消", "取消": "用户在弹窗中取消"}.get(result, result)
        try:
            if self.runtime is not None:
                self.runtime.approve(
                    approval["id"],
                    approved=approved,
                    by="Always-on 弹窗",
                    note=note,
                )
        except Exception as exc:
            self.console.log("APPROVAL", f"弹窗结果处理失败：{type(exc).__name__}: {exc}")


# -------------------------------------------------------------------- watcher
class LocalEventWatcher:
    def __init__(
        self,
        runtime,
        console: Console,
        directories: list[Path],
        *,
        interval: float = 2.0,
        system_checks: bool = True,
        system_interval: float = 30.0,
    ) -> None:
        self.runtime = runtime
        self.console = console
        self.directories = [directory.expanduser().resolve() for directory in directories]
        self.interval = max(0.5, float(interval))
        self.system_checks = system_checks
        self.system_interval = max(5.0, float(system_interval))
        self._snapshot: dict[str, tuple[int, int, bool]] = {}
        self._last_system = 0.0
        self._last_alert: dict[str, float] = {}
        self._stop = threading.Event()

    # ------------------------------------------------------------------ scan
    def _ignored(self, path: Path) -> bool:
        name = path.name
        if name in IGNORE_NAMES or name.startswith(IGNORE_PREFIXES):
            return True
        if name.startswith("."):
            return True
        return name.lower().endswith(IGNORE_SUFFIXES)

    def _scan(self) -> dict[str, tuple[int, int, bool]]:
        found: dict[str, tuple[int, int, bool]] = {}
        for directory in self.directories:
            if not directory.is_dir():
                continue
            try:
                entries = list(directory.iterdir())
            except OSError:
                continue
            for entry in entries:
                if self._ignored(entry):
                    continue
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                is_dir = entry.is_dir()
                if is_dir and entry.suffix.lower() not in DANGEROUS_EXT:
                    continue  # ignore ordinary folders
                found[str(entry)] = (int(stat.st_size), int(stat.st_mtime_ns), is_dir)
        return found

    def prime(self) -> None:
        self._snapshot = self._scan()
        self._last_system = 0.0
        files = sum(1 for _, _, is_dir in self._snapshot.values() if not is_dir)
        self.console.log(
            "NOTE",
            f"本机监控已就绪：{', '.join(str(d) for d in self.directories) or '（无目录）'} · "
            f"已记录 {files} 个现有文件（不会重复提醒）",
        )

    # ----------------------------------------------------------------- events
    def _event_text(self, directory: Path, entries: list[dict]) -> str:
        try:
            relative = directory.relative_to(Path.home())
            label = "~" if str(relative) == "." else f"~/{relative}"
        except ValueError:
            label = str(directory)
        dangerous = [entry for entry in entries if entry["dangerous"]]
        names = "、".join(
            f"{entry['name']}（{_human_size(entry['size'])}"
            + ("，可执行/安装包" if entry["dangerous"] else "")
            + "）"
            for entry in entries[:6]
        )
        extra = f" 等共 {len(entries)} 个" if len(entries) > 6 else ""
        text = f"本机文件监控：{label} 新增 {names}{extra}。"
        if dangerous:
            text += "其中包含可执行/安装类文件，需要用户确认后再处理。"
        return text

    def poll_once(self) -> int:
        current = self._scan()
        created = 0
        new_entries: dict[Path, list[dict]] = {}
        for path, meta in current.items():
            if path in self._snapshot:
                continue
            entry_path = Path(path)
            parent = entry_path.parent
            new_entries.setdefault(parent, []).append(
                {
                    "name": entry_path.name,
                    "path": str(entry_path),
                    "size": meta[0],
                    "mtime_ns": meta[1],
                    "is_dir": meta[2],
                    "ext": entry_path.suffix.lower(),
                    "dangerous": entry_path.suffix.lower() in DANGEROUS_EXT,
                }
            )
        # Modified existing files are common and noisy; refresh without an event.
        self._snapshot = current

        for directory, entries in new_entries.items():
            name = directory.name or "files"
            dangerous = any(entry["dangerous"] for entry in entries)
            kind = "needs_decision" if dangerous else ("files_batch" if len(entries) > 1 else "file_new")
            digest = hashlib.sha1(
                "|".join(f"{entry['path']}:{entry['mtime_ns']}" for entry in entries).encode()
            ).hexdigest()[:12]
            payload = {
                "directory": str(directory),
                "entries": entries,
                "dangerous": dangerous,
            }
            self.runtime.submit_event(
                source="mac",
                kind=kind,
                thread_key=f"mac:files:{name}",
                subject="local-files",
                text=self._event_text(directory, entries),
                payload=payload,
                priority=10 if dangerous else 0,
                dedupe_key=f"mac:files:{digest}",
            )
            created += 1

        created += self._system_events()
        return created

    # ----------------------------------------------------------------- system
    def _throttled(self, key: str, cooldown_s: float) -> bool:
        now = time.monotonic()
        if now - self._last_alert.get(key, 0.0) < cooldown_s:
            return False
        self._last_alert[key] = now
        return True

    def _system_events(self) -> int:
        if not self.system_checks:
            return 0
        now = time.monotonic()
        if now - self._last_system < self.system_interval:
            return 0
        self._last_system = now
        count = 0

        try:
            usage = shutil.disk_usage(str(Path.home()))
            free_pct = usage.free / usage.total * 100 if usage.total else 100.0
        except OSError:
            free_pct = 100.0
        if free_pct < 10 and self._throttled("disk", 3600):
            urgent = free_pct < 5
            text = (
                f"本机系统提醒：磁盘空间{'严重不足' if urgent else '不足'}，"
                f"剩余 {free_pct:.1f}%（约 {_human_size(usage.free)}）。"
                + ("建议立即清理，否则应用可能无法保存文件。" if urgent else "可以清理下载/缓存，或把大文件移到外置磁盘。")
            )
            self.runtime.submit_event(
                source="mac", kind="system_alert", thread_key="mac:system",
                subject="local-system", text=text, priority=10 if urgent else 0,
                dedupe_key=f"mac:disk:{int(time.time() // 3600)}",
            )
            count += 1

        battery = self._battery()
        if battery is not None and battery[0] <= 20 and battery[1] and self._throttled("battery", 1800):
            text = (
                f"本机系统提醒：电量仅剩 {battery[0]}%，当前未充电。"
                "如果需要长时间工作，建议现在接上电源。"
            )
            self.runtime.submit_event(
                source="mac", kind="system_alert", thread_key="mac:system",
                subject="local-system", text=text,
                dedupe_key=f"mac:battery:{battery[0]}:{int(time.time() // 1800)}",
            )
            count += 1
        return count

    @staticmethod
    def _battery() -> tuple[int, bool] | None:
        try:
            proc = subprocess.run(
                ["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5, check=False
            )
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        match = re.search(r"(\d+)%", proc.stdout)
        if not match:
            return None
        discharging = "discharging" in proc.stdout.lower()
        return int(match.group(1)), discharging

    # -------------------------------------------------------------------- run
    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                self.console.log("NOTE", f"本机监控轮询失败：{type(exc).__name__}: {exc}")
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()
