"""Worker profile, persona memory and workspace isolation tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from alwayson.capabilities import MockDeepSearch, MockVoiceCall
from alwayson.config import Settings
from alwayson.db import Database
from alwayson.memory import Memory
from alwayson.profiles import PROFILES, choose_profile, profile_tool_specs
from alwayson.store import Store
from alwayson.workspace import WorkspaceManager


class ProfileTest(unittest.TestCase):
    def test_profile_selection_and_capability_sets(self) -> None:
        desktop = choose_profile(
            {"thread_key": "mac:files:Desktop", "subject": "local-files", "text": "new file"}
        )
        research = choose_profile({"subject": "research", "text": "帮我做一次深度调研"})
        voice = choose_profile({"kind": "voice_request", "text": "外呼客户"})
        speculative = choose_profile({"subject": "search-api", "text": "看起来有点慢"}, speculative=True)
        self.assertEqual(desktop.name, "desktop")
        self.assertEqual(research.name, "research")
        self.assertEqual(voice.name, "voice")
        self.assertEqual(speculative.name, "speculative")

        desktop_tools = {s["function"]["name"] for s in profile_tool_specs(PROFILES["desktop"])}
        research_tools = {s["function"]["name"] for s in profile_tool_specs(PROFILES["research"])}
        voice_tools = {s["function"]["name"] for s in profile_tool_specs(PROFILES["voice"])}
        general_tools = {s["function"]["name"] for s in profile_tool_specs(PROFILES["general"])}
        self.assertNotIn("run_shell", desktop_tools)
        self.assertIn("deep_search", research_tools)
        self.assertIn("voice_call", voice_tools)
        self.assertNotIn("voice_call", general_tools)
        self.assertEqual(PROFILES["general"].strategy, "react")
        self.assertEqual(PROFILES["research"].strategy, "plan_execute")

    def test_profile_memory_is_loaded_into_context(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            settings = Settings(home=Path(tmp.name))
            store = Store(Database.open(settings.db_path))
            memory = Memory(store, settings)
            memory.seed_profile("research", "偏好带引用的研究报告")
            memory.seed_profile("research", "不应覆盖")
            context = memory.inline_context(profile_id="research")
            self.assertIn("Worker 画像", context)
            self.assertIn("偏好带引用的研究报告", context)
            self.assertNotIn("不应覆盖", context)
            store.db.close()
        finally:
            tmp.cleanup()

    def test_task_workspaces_are_isolated(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            base = Path(tmp.name)
            (base / "README.md").write_text("base", encoding="utf-8")
            manager = WorkspaceManager(base)
            first = manager.for_task("task_a")
            second = manager.for_task("task_b")
            first.write_text("note.txt", "only a")
            self.assertTrue((first.root / "note.txt").is_file())
            self.assertFalse((second.root / "note.txt").exists())
            self.assertEqual((first.root / "README.md").read_text(encoding="utf-8"), "base")
            self.assertNotEqual(first.root, second.root)
        finally:
            tmp.cleanup()

    def test_mock_capability_providers_are_explicitly_mock(self) -> None:
        hits = MockDeepSearch().search("retry timeout", limit=2)
        self.assertTrue(hits)
        self.assertTrue(hits[0].url.startswith("mock://"))
        transcript = MockVoiceCall().call(to="+10000000000", objective="confirm appointment")
        self.assertIn("MOCK CALL", transcript)
        self.assertIn("no real number dialed", transcript)


if __name__ == "__main__":
    unittest.main()
