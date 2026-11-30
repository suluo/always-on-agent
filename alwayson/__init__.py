"""alwayson — a small, dependency-free Always-on Agent runtime.

The design combines two public architectures:

* Anthropic, *Building always-on agents* (Nov 2026): the agent sleeps between
  Runs; an Event Inbox, Timers, durable Memory/Session, Deferred Tool Calls and
  an Outbox keep the work going across Runs.
* DeepSeek Harness, *Super-agent: towards a more autonomous agent system*
  (Oct 2026): a Router/Worker two-layer system with event triggers, two-level
  filtering, thread subscriptions (direct passthrough), speculative execution,
  Inline & Spill context, chain-of-recall, async tool calls and a Watchdog.

This package is a teaching implementation: compact, observable and runnable
with the Python standard library only.
"""

__version__ = "0.1.0"
