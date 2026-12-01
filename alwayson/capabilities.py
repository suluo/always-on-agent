"""Pluggable worker capabilities used by the demo.

Deep search and voice calls are intentionally provider interfaces with a mock
implementation: a local demo must not silently place real calls or pretend that
a mock search hit is a live web result. Production adapters implement the same
protocols and keep credentials outside the model context.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str


class DeepSearchProvider(Protocol):
    name: str

    def search(self, query: str, limit: int = 5) -> list[SearchHit]: ...


class VoiceCallProvider(Protocol):
    name: str

    def call(self, *, to: str, objective: str, allow_recording: bool = False) -> str: ...


class MockDeepSearch:
    name = "mock-deep-search"

    _CORPUS = [
        SearchHit(
            "Checkout retry policy — incident notes",
            "mock://knowledge/checkout-retry",
            "A retry timeout below 2500ms caused a retry storm and duplicate charge attempts under load.",
        ),
        SearchHit(
            "Payments observability handbook",
            "mock://knowledge/payments-observability",
            "Watch p95, error rate and duplicate-charge reports together; a healthy p95 baseline is ~180ms.",
        ),
        SearchHit(
            "Change management: production config",
            "mock://knowledge/change-management",
            "Production configuration changes require an explicit human approval and a post-change probe.",
        ),
    ]

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        words = {part for part in query.lower().replace("-", " ").split() if len(part) > 2}
        hit = [item for item in self._CORPUS if any(word in (item.title + " " + item.snippet).lower() for word in words)]
        return (hit or self._CORPUS)[: max(1, min(5, limit))]


class MockVoiceCall:
    name = "mock-voice-call"

    def call(self, *, to: str, objective: str, allow_recording: bool = False) -> str:
        if not to or not objective:
            raise ValueError("to and objective are required")
        recording = "recording enabled" if allow_recording else "recording disabled"
        return (
            f"[MOCK CALL · no real number dialed]\n"
            f"to: {to}\nobjective: {objective}\n{recording}\n"
            "result: the mock callee confirmed the appointment and asked for a written follow-up.\n"
            "transcript: “Yes, I can do that. Please send the details by message.”"
        )


DEEP_SEARCH: DeepSearchProvider = MockDeepSearch()
VOICE_CALL: VoiceCallProvider = MockVoiceCall()
