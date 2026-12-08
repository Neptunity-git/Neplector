"""タスク 0037 の受け入れのテスト（Claude が書いた。実装担当は変えない）。画像を読む：指示文・返事の読み取り・2つのモデルの結果をまとめる（ADR 0063）。
AI 係は偽物。架空の値だけを使う。"""

import unittest

from neplector.image_reading import (
    DESCRIBE_PROMPT,
    DESCRIPTION_MAX_CHARS,
    KINDS,
    PROMPT_VERSION,
    ImageReading,
    ImageReadingError,
    parse_description,
    read_image,
)

IMAGE = b"\x89PNG\r\n\x1a\nfake-image"


class FakeLlm:
    """呼ばれた (指示文, 画像) を覚え、決めた返事を順に返す。例外を入れておくと、それを出す。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, prompt, image):
        self.calls.append((prompt, image))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class ConstantsTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(KINDS, ("photo", "screenshot", "illustration", "document", "other"))

    def test_prompt(self):
        self.assertEqual(PROMPT_VERSION, "1")
        for word in KINDS + ("JSON", "kind", "description"):
            self.assertIn(word, DESCRIBE_PROMPT)
        self.assertNotIn('"text"', DESCRIBE_PROMPT)   # 文字は PaddleOCR が読む（ADR 0063 判断6 の追記）
        self.assertEqual(DESCRIPTION_MAX_CHARS, 500)


class ParseDescriptionTest(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(parse_description('{"kind": "photo", "description": "机の上に本がある。"}'),
                         ("photo", "机の上に本がある。"))

    def test_json_inside_other_text(self):
        reply = 'はい。\n```json\n{"kind": "screenshot", "description": "設定の画面。"}\n```'
        self.assertEqual(parse_description(reply), ("screenshot", "設定の画面。"))

    def test_kind_is_trimmed_and_lowered(self):
        self.assertEqual(parse_description('{"kind": " Document ", "description": "表"}'), ("document", "表"))

    def test_unknown_kind_becomes_other(self):
        for kind in ('"diagram"', '""', "3", "null", '["photo"]'):
            with self.subTest(kind=kind):
                self.assertEqual(parse_description('{"kind": %s, "description": "図"}' % kind), ("other", "図"))

    def test_missing_kind_becomes_other(self):
        self.assertEqual(parse_description('{"description": "図"}'), ("other", "図"))

    def test_description_is_trimmed(self):
        self.assertEqual(parse_description('{"kind": "photo", "description": "  空。\\n "}'), ("photo", "空。"))

    def test_long_description_is_cut(self):
        kind, description = parse_description('{"kind": "photo", "description": "%s"}' % ("あ" * 600))
        self.assertEqual(description, "あ" * 500)

    def test_unreadable(self):
        for reply in (
            "",
            "JSON ではない",
            '{"kind": "photo", "description": "途中',     # 閉じていない
            "}{",
            '["photo", "空"]',                             # 辞書でない
            '{"kind": "photo"}',                           # 説明が無い
            '{"kind": "photo", "description": 3}',         # 説明が文字列でない
            '{"kind": "photo", "description": "   "}',     # 説明が空
        ):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                parse_description(reply)


class ReadImageTest(unittest.TestCase):
    def test_reads_text_and_description(self):
        text_llm = FakeLlm("  1行目\n2行目\n")
        describe_llm = FakeLlm('{"kind": "screenshot", "description": "予定の一覧。"}')
        reading = read_image(IMAGE, text_llm, describe_llm)
        self.assertEqual(reading, ImageReading(kind="screenshot", description="予定の一覧。", text="1行目\n2行目"))
        self.assertEqual(text_llm.calls, [("", IMAGE)])
        self.assertEqual(describe_llm.calls, [(DESCRIBE_PROMPT, IMAGE)])

    def test_no_text(self):
        reading = read_image(IMAGE, FakeLlm(" \n"), FakeLlm('{"kind": "photo", "description": "夕焼け。"}'))
        self.assertEqual(reading.text, "")

    def test_asks_again_once_when_unreadable(self):
        describe_llm = FakeLlm("だめ", '{"kind": "illustration", "description": "猫の絵。"}')
        reading = read_image(IMAGE, FakeLlm("ねこ"), describe_llm)
        self.assertEqual((reading.kind, reading.description), ("illustration", "猫の絵。"))
        self.assertEqual(describe_llm.calls, [(DESCRIBE_PROMPT, IMAGE)] * 2)

    def test_gives_up_after_second_unreadable(self):
        describe_llm = FakeLlm("だめ", "まただめ")
        with self.assertRaises(ImageReadingError):
            read_image(IMAGE, FakeLlm("ねこ"), describe_llm)
        self.assertEqual(len(describe_llm.calls), 2)

    def test_reading_error_is_a_value_error(self):
        self.assertTrue(issubclass(ImageReadingError, ValueError))

    def test_text_failure_stops_before_describing(self):
        describe_llm = FakeLlm('{"kind": "photo", "description": "空。"}')
        with self.assertRaises(ConnectionError):
            read_image(IMAGE, FakeLlm(ConnectionError("届かない")), describe_llm)
        self.assertEqual(describe_llm.calls, [])

    def test_describe_failure_passes_through(self):
        with self.assertRaises(ConnectionError):
            read_image(IMAGE, FakeLlm("ねこ"), FakeLlm(ConnectionError("届かない")))

    def test_value_error_from_describe_llm_is_not_asked_again(self):
        # AI 係が出した ValueError は「返事が読めない」ではない。呼び直さず、そのまま出す（ImageReadingError にしない）
        describe_llm = FakeLlm(ValueError("AI 係の失敗"), '{"kind": "photo", "description": "空。"}')
        with self.assertRaises(ValueError) as caught:
            read_image(IMAGE, FakeLlm("ねこ"), describe_llm)
        self.assertNotIsInstance(caught.exception, ImageReadingError)
        self.assertEqual(len(describe_llm.calls), 1)

    def test_value_error_from_second_describe_call_passes_through(self):
        describe_llm = FakeLlm("だめ", ValueError("AI 係の失敗"))
        with self.assertRaises(ValueError) as caught:
            read_image(IMAGE, FakeLlm("ねこ"), describe_llm)
        self.assertNotIsInstance(caught.exception, ImageReadingError)
        self.assertEqual(len(describe_llm.calls), 2)


if __name__ == "__main__":
    unittest.main()
