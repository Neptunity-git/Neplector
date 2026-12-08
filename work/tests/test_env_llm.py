import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from neplector.env import load_env
from neplector.llm import DEFAULT_MODEL, Usage, make_claude_llm


class LoadEnvTests(unittest.TestCase):
    def _write(self, text: str) -> Path:
        directory = tempfile.mkdtemp()
        path = Path(directory) / ".env"
        path.write_text(text, encoding="utf-8")
        return path

    def test_loads_keys_and_returns_names_only(self) -> None:
        path = self._write("# コメント\n\nNP_TEST_A=abc\nNP_TEST_B = \"quoted value\"\nNP_TEST_C='single'\n")
        with mock.patch.dict(os.environ, {}, clear=False):
            names = load_env(path)
            self.assertEqual(names, ["NP_TEST_A", "NP_TEST_B", "NP_TEST_C"])
            self.assertEqual(os.environ["NP_TEST_A"], "abc")
            self.assertEqual(os.environ["NP_TEST_B"], "quoted value")
            self.assertEqual(os.environ["NP_TEST_C"], "single")
            for key in names:
                del os.environ[key]

    def test_empty_values_and_bad_lines_are_ignored(self) -> None:
        path = self._write("NP_TEST_EMPTY=\nno equals sign\n=novalue\n")
        with mock.patch.dict(os.environ, {}, clear=False):
            self.assertEqual(load_env(path), [])
            self.assertNotIn("NP_TEST_EMPTY", os.environ)

    def test_does_not_override_existing_environment(self) -> None:
        path = self._write("NP_TEST_KEEP=from_file\n")
        with mock.patch.dict(os.environ, {"NP_TEST_KEEP": "from_env"}):
            self.assertEqual(load_env(path), [])
            self.assertEqual(os.environ["NP_TEST_KEEP"], "from_env")

    def test_missing_file_is_fine(self) -> None:
        self.assertEqual(load_env(Path(tempfile.mkdtemp()) / "nothing.env"), [])


class FakeClient:
    def __init__(self, response) -> None:
        self.calls: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)
        self._response = response

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._response


def make_response(blocks, stop_reason="end_turn", input_tokens=100, output_tokens=20):
    return SimpleNamespace(
        content=blocks,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


class MakeClaudeLlmTests(unittest.TestCase):
    def test_returns_text_and_sends_prompt(self) -> None:
        blocks = [SimpleNamespace(type="text", text='{"judgments": '), SimpleNamespace(type="text", text="[]}")]
        client = FakeClient(make_response(blocks))
        llm = make_claude_llm(client=client, max_tokens=123, effort="low")
        self.assertEqual(llm("指示文"), '{"judgments": []}')
        call = client.calls[0]
        self.assertEqual(call["model"], "claude-haiku-5-5")
        self.assertEqual(DEFAULT_MODEL, "claude-haiku-5-5")
        self.assertEqual(call["max_tokens"], 123)
        self.assertEqual(call["output_config"], {"effort": "low"})
        self.assertNotIn("temperature", call)
        self.assertEqual(call["messages"], [{"role": "user", "content": "指示文"}])

    def test_non_text_blocks_are_skipped(self) -> None:
        blocks = [SimpleNamespace(type="thinking", thinking="..."), SimpleNamespace(type="text", text="ok")]
        llm = make_claude_llm(client=FakeClient(make_response(blocks)))
        self.assertEqual(llm("p"), "ok")

    def test_usage_is_counted(self) -> None:
        usage = Usage()
        ok = make_response([SimpleNamespace(type="text", text="a")], input_tokens=1000, output_tokens=200)
        llm = make_claude_llm(client=FakeClient(ok), usage=usage)
        llm("p")
        llm("p")
        self.assertEqual((usage.calls, usage.input_tokens, usage.output_tokens), (2, 2000, 400))
        self.assertEqual((usage.truncated, usage.refused), (0, 0))

    def test_truncation_and_refusal_are_counted_not_raised(self) -> None:
        usage = Usage()
        cut = make_response([SimpleNamespace(type="text", text='{"judg')], stop_reason="max_tokens")
        refused = make_response([], stop_reason="refusal")
        self.assertEqual(make_claude_llm(client=FakeClient(cut), usage=usage)("p"), '{"judg')
        self.assertEqual(make_claude_llm(client=FakeClient(refused), usage=usage)("p"), "")
        self.assertEqual((usage.truncated, usage.refused), (1, 1))

    def test_cost_estimate(self) -> None:
        usage = Usage(calls=1, input_tokens=1_000_000, output_tokens=100_000)
        self.assertAlmostEqual(usage.cost_usd("claude-haiku-5-5"), 0.10 + 0.05)
        self.assertAlmostEqual(usage.cost_usd("claude-sonnet-5-5"), 2.0 + 1.0)
        self.assertIsNone(usage.cost_usd("unknown-model"))

    def test_importing_module_does_not_require_sdk(self) -> None:
        # SDK は make_claude_llm(client=None) のときにだけ読み込む
        self.assertNotIn("anthropic", sys.modules.get("neplector.llm").__dict__)


if __name__ == "__main__":
    unittest.main()
