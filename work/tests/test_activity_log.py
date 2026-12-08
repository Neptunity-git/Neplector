import unittest

from neplector.activity_log import MAX_CHARS, format_line, post_log


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple] = []
        self.fail = fail

    def post_message(self, channel_id, content, image=None, silent=True):
        if self.fail:
            raise RuntimeError("down")
        self.calls.append((channel_id, content, silent))
        return {"id": "m1"}


class FormatLineTests(unittest.TestCase):
    def test_small_text_prefix_and_one_line(self) -> None:
        self.assertEqual(format_line("✅", "更新が\n完了   しました"), "-# ✅ 更新が 完了 しました")

    def test_mentions_are_defused(self) -> None:
        line = format_line("❌", "失敗: <@123456> と <@!42> と <@&7> と @everyone と @here と <#99>")
        for bad in ("<@", "<#", "@everyone", "@here"):
            self.assertNotIn(bad, line)
        self.assertTrue(line.startswith("-# ❌ "))

    def test_long_text_is_cut(self) -> None:
        line = format_line("ℹ️", "あ" * 1000)
        self.assertEqual(len(line), len("-# ℹ️ ") + MAX_CHARS)
        self.assertTrue(line.endswith("…"))


class PostLogTests(unittest.TestCase):
    def test_posts_silently_and_reports_success(self) -> None:
        client = FakeClient()
        self.assertTrue(post_log(client, "c1", "✅", "ok"))
        self.assertEqual(client.calls, [("c1", "-# ✅ ok", True)])

    def test_a_failure_to_send_is_swallowed(self) -> None:
        self.assertFalse(post_log(FakeClient(fail=True), "c1", "✅", "ok"))


if __name__ == "__main__":
    unittest.main()
