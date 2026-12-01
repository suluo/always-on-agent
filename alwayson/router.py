"""Router: the scheduling layer.

The Router owns global context and is the only component allowed to create work.
It batches inbound events, asks the model for one decision per event, then:

* ``act`` / ``speculate`` — create a Task + an isolated Worker Session and hand
  the event over (a re-queued event pinned to that session);
* ``attach`` — bind a new thread to an existing Task's session, so later events on
  that thread bypass the Router entirely (direct passthrough);
* ``ignore`` — the semantic half of the two-level filter.

The Router never replies to users, never runs tools, and never blocks on a Worker.
"""

from __future__ import annotations

import time

from .config import Settings
from .console import Console
from .context import SessionContext
from .llm import LLM
from .memory import Memory
from .profiles import choose_profile
from .prompts import ROUTER_SYSTEM, router_user_prompt
from .store import ACTIVE_TASK_STATUSES, Store
from .util import clip, parse_json_loose, uj


class Router:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        llm: LLM,
        console: Console,
        context: SessionContext,
        memory: Memory,
    ) -> None:
        self.store = store
        self.settings = settings
        self.llm = llm
        self.console = console
        self.context = context
        self.memory = memory

    # ------------------------------------------------------------------ public
    def handle(self, events: list[dict]) -> str:
        if not events:
            return "empty"
        session = self.store.router_session()
        run_id = self.store.start_run(session["id"], "router", events[0]["id"])
        self.store.set_session_status(session["id"], "running")
        self.store.touch_session(session["id"])
        started = time.monotonic()
        system = ROUTER_SYSTEM + "\n\n### 长期规则\n" + (self.memory.inline_context() or "（无）")

        cards = [self._card(event) for event in events]
        active = self.store.active_tasks()
        prompt = router_user_prompt(cards, active)
        self.store.append_log(session["id"], "user", "message", {"text": prompt}, run_id=run_id)
        self.store.metric("router_batches")
        self.store.metric("router_batch_size", value=len(events))

        try:
            messages = self.context.build(self.store.get_session(session["id"]))  # type: ignore[arg-type]
            response = self.llm.chat(system=system, messages=messages, purpose="router")
            decisions = self._parse(response.text, events)
        except Exception as exc:
            self.store.metric("router_errors")
            self.console.log("ROUTER", f"决策失败：{type(exc).__name__}: {exc}；事件将重试")
            self.store.append_log(
                session["id"], "assistant", "message", {"text": f"[router error] {exc}"}, run_id=run_id
            )
            for event in events:
                self.store.fail_event(event["id"], f"router error: {exc}")
            self.store.finish_run(run_id, "failed", error=str(exc))
            self._sleep_out(session["id"])
            return "error"

        self.store.append_log(
            session["id"],
            "assistant",
            "message",
            {"text": f"[router decisions] {response.text[:4000]}"},
            run_id=run_id,
        )
        self.console.log(
            "ROUTER",
            f"批处理 {len(events)} 条事件（活跃任务 {len(active)}）→ {len(decisions)} 项决策",
        )
        executed = self._execute(events, decisions, created={})
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self.store.metric("router_latency_ms", value=elapsed_ms)
        self.store.finish_run(run_id, "done", outcome=f"{executed} decisions")
        self._sleep_out(session["id"])
        self.context.maybe_compact(self.store.get_session(session["id"]), system)  # type: ignore[arg-type]
        return "done"

    # ------------------------------------------------------------------- cards
    def _card(self, event: dict) -> dict:
        payload = uj(event.get("payload"), {}) or {}
        related = self.store.find_task_by_subject(event.get("subject"))
        related_task = None
        if related:
            related_task = {
                "id": related["id"],
                "title": related["title"],
                "status": related["status"],
                "thread": related.get("thread_key"),
            }
        return {
            "event_id": event["id"],
            "source": event["source"],
            "kind": event["kind"],
            "thread": event.get("thread_key"),
            "subject": event.get("subject"),
            "text": clip(event.get("text", ""), 1200),
            "sender": payload.get("sender"),
            "addressed_to_agent": bool(payload.get("addressed_to_agent")),
            "related_task": related_task,
        }

    # ------------------------------------------------------------------ parsing
    def _parse(self, text: str, events: list[dict]) -> list[dict]:
        parsed = parse_json_loose(text)
        if isinstance(parsed, dict):
            parsed = parsed.get("decisions")
        if not isinstance(parsed, list):
            raise ValueError(f"router did not return a JSON array: {clip(text, 200)}")
        by_event: dict[str, dict] = {}
        for item in parsed:
            if isinstance(item, dict) and item.get("event_id"):
                by_event[str(item["event_id"])] = item
        decisions: list[dict] = []
        for event in events:
            decision = by_event.get(event["id"])
            if decision is None:
                raise ValueError(f"router omitted a decision for {event['id']}")
            action = str(decision.get("action") or "ignore")
            if action not in ("act", "speculate", "attach", "ignore"):
                action = "ignore"
            decision["action"] = action
            decisions.append(decision)
        return decisions

    # ---------------------------------------------------------------- execution
    def _execute(self, events: list[dict], decisions: list[dict], created: dict[str, dict]) -> int:
        executed = 0
        for event, decision in zip(events, decisions):
            action = decision["action"]
            if event.get("kind") == "needs_decision" and action == "ignore":
                action = "act"
                decision["action"] = "act"
                decision["title"] = f"需要确认：{clip(event.get('text'), 40)}"
                decision["assignment"] = (
                    f"{event.get('text')}\n\n这是需要用户决定的本机事件。"
                    "必须调用 ask_user 让用户确认，不要自行执行任何文件操作。"
                )
                decision["reason"] = "本机 needs_decision 事件不能静默忽略"
            try:
                if action == "ignore":
                    self._ignore(event, decision)
                elif action in ("act", "speculate"):
                    existing = self.store.find_task_by_subject(event.get("subject")) or created.get(
                        event.get("subject") or ""
                    )
                    if existing:
                        action = "attach"
                        decision["task_id"] = existing["id"]
                        decision["reason"] = f"{decision.get('reason', '')}；同一主题已有任务，合并".strip("；")
                        self._attach(event, decision, existing)
                    else:
                        task = self._spawn(event, decision, speculative=action == "speculate")
                        if event.get("subject"):
                            created[event["subject"]] = task
                elif action == "attach":
                    task = self.store.get_task(decision.get("task_id") or "") if decision.get("task_id") else None
                    task = task or self.store.find_task_by_subject(event.get("subject"))
                    if task is None:
                        task = self._spawn(event, decision, speculative=False)
                    else:
                        self._attach(event, decision, task)
                executed += 1
            except Exception as exc:
                self.console.log("ROUTER", f"执行决策失败 {event['id']}：{exc}；事件重试")
                self.store.fail_event(event["id"], f"router execute error: {exc}")
        return executed

    def _ignore(self, event: dict, decision: dict) -> None:
        reason = str(decision.get("reason") or "router ignored")
        self.store.finish_event(event["id"], "ignored", reason)
        self.store.metric("filtered_semantic", tags={"reason": clip(reason, 40)})
        self.store.metric("router_decisions", tags={"action": "ignore"})
        self.console.log("FILTER", f"语义层忽略 {event['id']}「{clip(event.get('text'), 60)}」：{reason}")

    def _spawn(self, event: dict, decision: dict, speculative: bool) -> dict:
        thread_key = event.get("thread_key") or f"timer:{event.get('subject') or 'system'}"
        thread = self.store.get_thread(thread_key)
        if thread is None:
            thread = self.store.upsert_thread(
                thread_key,
                channel=event.get("source") or "manual",
                title=f"{event.get('subject') or '系统'} · {event.get('source')}",
                subject=event.get("subject"),
            )
        title = str(decision.get("title") or f"处理：{clip(event.get('text'), 30)}")
        goal = str(decision.get("assignment") or event.get("text") or "")
        profile = choose_profile(event, speculative=speculative)
        task_id = self.store.create_task(
            title=title,
            goal=goal,
            thread_key=thread_key,
            subject=event.get("subject"),
            mode="speculative" if speculative else "normal",
            profile_id=profile.name,
            status="active",
        )
        session_id = self.store.create_session(
            "worker", thread_key, task_id, status="idle", profile_id=profile.name
        )
        self.store.update_task(task_id, owner_session=session_id)
        self.store.bind_thread(thread_key, session_id, task_id, subject=event.get("subject"))
        assignment = (
            f"[任务] {title}\n"
            f"[模式] {'主动巡查（只调查与建议，不修改生产）' if speculative else '常规任务'}\n"
            f"[Worker profile] {profile.name} · {profile.label}\n"
            f"[Strategy] {profile.strategy}\n"
            f"[Capabilities] {', '.join(profile.capabilities)}\n"
            f"[主题] {event.get('subject') or '-'}\n"
            f"[目标] {goal}\n"
            f"[触发] {event.get('source')}/{thread_key}: {event.get('text')}"
        )
        self.store.append_log(session_id, "user", "message", {"text": assignment})
        self.store.requeue_event(event["id"], session_id=session_id, task_id=task_id)
        self.store.metric("router_decisions", tags={"action": "speculate" if speculative else "act"})
        self.store.metric("tasks_created", tags={"mode": "speculative" if speculative else "normal"})
        self.console.log(
            "ROUTER",
            f"{'speculate' if speculative else 'act'}「{clip(title, 40)}」→ 任务 {task_id} / 会话 {session_id}"
            f" / profile {profile.name}",
            detail=f"理由：{decision.get('reason')}",
        )
        return self.store.get_task(task_id)  # type: ignore[return-value]

    def _attach(self, event: dict, decision: dict, task: dict) -> None:
        session = self.store.get_session(task.get("owner_session") or "") or self.store.session_for_task(task["id"])
        if not session:
            raise RuntimeError(f"task {task['id']} has no worker session")
        thread_key = event.get("thread_key")
        if thread_key:
            if self.store.get_thread(thread_key) is None:
                self.store.upsert_thread(
                    thread_key,
                    channel=event.get("source") or "manual",
                    title=f"{task.get('subject') or task['title']} · {event.get('source')}",
                    subject=task.get("subject"),
                )
            self.store.bind_thread(thread_key, session["id"], task["id"], subject=task.get("subject"))
        self.store.requeue_event(event["id"], session_id=session["id"], task_id=task["id"])
        if task["status"] not in ACTIVE_TASK_STATUSES:
            self.store.update_task(task["id"], status="active")
        self.store.metric("router_decisions", tags={"action": "attach"})
        self.store.metric("events_attached")
        self.console.log(
            "ROUTER",
            f"attach → 任务 {task['id']} / 会话 {session['id']}，线程 {thread_key or '-'} 已订阅（后续事件直通）",
            detail=f"理由：{decision.get('reason')}",
        )

    def _sleep_out(self, session_id: str) -> None:
        self.store.set_session_status(session_id, "idle")
