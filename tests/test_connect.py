"""Tests for the DSH connection import and the DeepSeek Messages adapter wire format."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alwayson.config import Settings
from alwayson.connect import env_values, read_dsh_connection, write_env
from alwayson.llm import DeepSeekMessagesLLM
from alwayson.tools import worker_tool_specs

CREDENTIALS = """version: 1
records:
  client-connection/browser-session:
    kind: grant
    payload:
      version: 1
      secret: browser-secret
  deepseek-account-platform/default:
    kind: grant
    payload:
      version: 1
      token: test-token-abc123
      issuer: https://platform.deepseek.com
"""

PATCH = """- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: deepseek-account
    model: deepseek-flash
    reasoningEffort: max
"""


class ConnectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "profiles" / "desktop").mkdir(parents=True)
        (self.home / ".credentials.yaml").write_text(CREDENTIALS, encoding="utf-8")
        (self.home / ".anonymous-user-id").write_text("anon-id", encoding="utf-8")
        (self.home / "profiles" / "desktop" / "cordis.patch.yml").write_text(PATCH, encoding="utf-8")
        self.env_patch = patch.dict(
            os.environ,
            {"DSH_HOME": str(self.home), "DSH_PROFILE": "desktop", "DEEPSEEK_BASE_URL": ""},
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_reads_current_profile_model_and_account_grant(self) -> None:
        connection = read_dsh_connection()
        self.assertEqual(connection.provider, "deepseek-account")
        self.assertEqual(connection.model, "deepseek-flash")
        self.assertEqual(connection.token, "test-token-abc123")
        self.assertEqual(connection.user_id, "anon-id")
        self.assertEqual(connection.base_url, "https://api.deepseek.com/anthropic")
        self.assertIn("x-dsh-auth-token", env_values(connection)["AOA_AUTH_HEADER"])
        # The secret must not leak through repr/public diagnostics.
        self.assertNotIn("test-token-abc123", repr(connection))
        self.assertNotIn("test-token-abc123", str(connection.public()))

    def test_write_env_is_private_and_preserves_unmanaged_lines(self) -> None:
        env_path = self.home / ".env"
        env_path.write_text("AOA_SPEED=2\nOTHER=keep\nAOA_LLM=mock\n", encoding="utf-8")
        connection = read_dsh_connection()
        write_env(env_path, env_values(connection))
        text = env_path.read_text(encoding="utf-8")
        self.assertIn("OTHER=keep", text)
        self.assertIn("AOA_SPEED=2", text)
        self.assertIn("AOA_LLM=deepseek-messages", text)
        self.assertIn("AOA_API_KEY=test-token-abc123", text)
        self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)


class MessagesAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        settings = Settings(
            home=Path(self.tmp.name),
            llm="deepseek-messages",
            model="deepseek-flash",
            api_key="test-key",
            base_url="https://example.test/anthropic",
            auth_header="x-dsh-auth-token",
            user_id="user-1",
        )
        self.llm = DeepSeekMessagesLLM(settings)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_endpoint_and_headers(self) -> None:
        self.assertEqual(self.llm.url, "https://example.test/anthropic/v1/messages")
        self.assertEqual(self.llm.headers["x-dsh-auth-token"], "test-key")
        self.assertEqual(self.llm.headers["anthropic-version"], "2023-06-01")
        self.assertEqual(self.llm.headers["x-deepseek-harness-user-id"], "user-1")
        self.assertNotIn("authorization", self.llm.headers)

    def test_openai_style_tools_are_converted_to_input_schema(self) -> None:
        tools = self.llm._wire_tools(worker_tool_specs())
        names = [tool["name"] for tool in tools]
        self.assertIn("observe_metrics", names)
        for tool in tools:
            self.assertIn("input_schema", tool)
            self.assertNotIn("function", tool)

    def test_tool_history_uses_anthropic_content_blocks(self) -> None:
        wire = self.llm._wire_messages(
            [
                {"role": "user", "content": "investigate"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "call_1", "name": "observe_metrics", "arguments": {"service": "checkout-api"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "call_1", "name": "observe_metrics", "content": "p95=1s"},
                {"role": "user", "content": "continue"},
            ]
        )
        self.assertEqual(wire[0]["role"], "user")
        self.assertEqual(wire[1]["role"], "assistant")
        self.assertEqual(wire[1]["content"][0]["type"], "tool_use")
        self.assertEqual(wire[1]["content"][0]["input"], {"service": "checkout-api"})
        self.assertEqual(wire[2]["role"], "user")
        self.assertEqual(wire[2]["content"][0]["type"], "tool_result")
        self.assertEqual(wire[2]["content"][0]["tool_use_id"], "call_1")
        self.assertEqual(wire[3]["content"][0]["text"], "continue")

    def test_api_key_uses_x_api_key_when_header_is_omitted(self) -> None:
        settings = Settings(
            home=Path(self.tmp.name),
            llm="deepseek-messages",
            model="deepseek-flash",
            api_key="sk-test-key",
            base_url="https://api.deepseek.com/anthropic",
        )
        llm = DeepSeekMessagesLLM(settings)
        self.assertEqual(llm.headers["x-api-key"], "sk-test-key")
        self.assertNotIn("x-dsh-auth-token", llm.headers)

    def test_consecutive_user_messages_are_merged(self) -> None:
        wire = self.llm._wire_messages(
            [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
        )
        self.assertEqual(len(wire), 1)
        self.assertEqual([block["text"] for block in wire[0]["content"]], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
