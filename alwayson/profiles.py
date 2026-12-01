"""First-class Worker profiles.

A profile is a capability/policy composition, not a closed worker taxonomy. The
Worker still owns the whole task; the profile decides which hands, context,
memory scope and execution strategy it receives.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .tools import DESKTOP_TOOLS, worker_tool_specs

LEGACY_TOOLS = (
    "observe_metrics",
    "search_code",
    "read_file",
    "apply_patch",
    "run_shell",
    "apply_prod_config",
    "remember",
    "recall",
    "read_artifact",
    "schedule_followup",
    "start_job",
    "publish",
    "ask_user",
    "finish",
)


@dataclass(frozen=True)
class WorkerProfile:
    name: str
    label: str
    description: str
    instructions: str
    tools: tuple[str, ...]
    capabilities: tuple[str, ...]
    strategy: str = "react"
    memory_scope: str = ""
    isolated_workspace: bool = True
    risk_policy: str = "normal"

    def public(self) -> dict:
        data = asdict(self)
        data["memory_scope"] = self.memory_scope or f"profile:{self.name}"
        data["tool_count"] = len(self.tools)
        return data


def _profile(**kwargs) -> WorkerProfile:
    data = dict(kwargs)
    data.setdefault("memory_scope", f"profile:{data['name']}")
    return WorkerProfile(**data)


PROFILES: dict[str, WorkerProfile] = {
    p.name: p
    for p in [
        _profile(
            name="general",
            label="通用",
            description="完整任务执行者：代码、shell、指标、后台任务与交付。",
            instructions="你是完整任务执行者。先观察事实，再行动；完成整个任务并用 finish 交付结果。",
            tools=LEGACY_TOOLS,
            capabilities=("code", "shell", "metrics", "jobs", "memory", "delivery"),
            strategy="react",
            risk_policy="normal",
        ),
        _profile(
            name="desktop",
            label="桌面",
            description="本机看护：只提醒、确认和记忆，没有 shell/文件修改。",
            instructions="你在用户的 Mac 上值守。只提醒、请求确认和记忆；不要读取文件内容或执行任何系统操作。",
            tools=tuple(DESKTOP_TOOLS),
            capabilities=("notify", "confirm", "memory"),
            strategy="react",
            isolated_workspace=False,
            risk_policy="read_only",
        ),
        _profile(
            name="research",
            label="研究",
            description="深度搜索、引用、artifact 汇总；不直接修改生产。",
            instructions="你是研究型 Worker。使用 deep_search 获取来源，区分 mock 与真实来源，保留引用；不要修改生产配置。",
            tools=(
                "deep_search",
                "read_file",
                "search_code",
                "read_artifact",
                "observe_metrics",
                "remember",
                "recall",
                "publish",
                "ask_user",
                "finish",
                "start_job",
            ),
            capabilities=("deep_search", "research", "memory", "delivery"),
            strategy="plan_execute",
            risk_policy="read_only",
        ),
        _profile(
            name="voice",
            label="电话",
            description="外呼/电话任务：明确 consent，高风险审批，保留转写。",
            instructions="你是语音任务 Worker。外呼前必须获得明确 consent；任何电话都是高风险动作，等待人工批准。记录 objective 和转写，不要编造通话结果。",
            tools=("voice_call", "ask_user", "remember", "recall", "publish", "finish"),
            capabilities=("voice_call", "consent", "memory", "delivery"),
            strategy="react",
            risk_policy="high_risk",
        ),
        _profile(
            name="speculative",
            label="巡查",
            description="主动调查与建议；不修改生产，不安排 follow-up。",
            instructions="你是主动巡查 Worker。只调查、验证和给出建议；不修改生产、不安排 follow-up；完成后用 finish 结束。",
            tools=LEGACY_TOOLS,
            capabilities=("investigate", "evidence", "memory", "proposal"),
            strategy="react",
            risk_policy="observe_only",
        ),
    ]
}


def get_profile(name: str | None) -> WorkerProfile:
    return PROFILES.get(name or "", PROFILES["general"])


def choose_profile(event: dict, *, speculative: bool = False) -> WorkerProfile:
    subject = (event.get("subject") or "").lower()
    thread = (event.get("thread_key") or "").lower()
    kind = (event.get("kind") or "").lower()
    text = (event.get("text") or "").lower()

    if subject in ("local-files", "local-system") or thread.startswith("mac:"):
        return PROFILES["desktop"]
    if speculative:
        return PROFILES["speculative"]
    if kind in ("voice_request", "call_request") or subject in ("voice", "phone", "telephony"):
        return PROFILES["voice"]
    if any(term in text for term in ("打电话", "外呼", "电话联系", "voice call")):
        return PROFILES["voice"]
    if kind in ("research", "deep_research") or subject in ("research", "deep-search", "deepsearch"):
        return PROFILES["research"]
    if any(term in text for term in ("深度调研", "调研一下", "查资料", "deep search", "deep research")):
        return PROFILES["research"]
    return PROFILES["general"]


def profile_tool_specs(profile: WorkerProfile) -> list[dict]:
    allowed = set(profile.tools)
    return [spec for spec in worker_tool_specs() if spec["function"]["name"] in allowed]


def profile_capabilities(profile: WorkerProfile) -> list[str]:
    return list(profile.capabilities)


def profile_dict(profile: WorkerProfile) -> dict:
    return profile.public()


def available_profiles() -> list[dict]:
    return [profile_dict(profile) for profile in PROFILES.values()]
