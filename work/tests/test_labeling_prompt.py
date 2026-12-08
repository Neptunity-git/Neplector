import json
import unittest

from neplector.labeling_prompt import DEFINITIONS, EXAMPLE, PROMPT_VERSION, build_prompt
from neplector.reading import LABELS, TARGETS
from neplector.transcript import Transcript

TEXT = "m1 メンバーA 09:00: こんにちは"


class PromptTests(unittest.TestCase):
    def test_every_label_is_defined_and_listed_in_order(self) -> None:
        self.assertEqual(PROMPT_VERSION, "2")
        self.assertEqual(tuple(DEFINITIONS), LABELS)
        self.assertTrue(set(TARGETS) <= set(LABELS))
        prompt = build_prompt(Transcript(text=TEXT), ("料理", "大学"))
        for label in LABELS:
            self.assertIn(f"- {label}：", prompt)
        self.assertIn("すでにある話題：料理、大学。", prompt)
        self.assertTrue(prompt.endswith(TEXT))
        self.assertNotIn("から後の発言だけ", prompt)

    def test_first_message_rule(self) -> None:
        self.assertIn("印を付けるのは、m5 から後の発言だけです", build_prompt(Transcript(text=TEXT), (), "m5"))

    def test_no_service_words_no_evaluation_no_mood(self) -> None:
        prompt = build_prompt(Transcript(text=TEXT))
        for word in ("町", "表彰", "盛り上げ", "鋭い", "mood", "events", "livening", "insight"):
            self.assertNotIn(word, prompt)
        self.assertIn("心や体の状態", prompt)                     # 理由の文に内面の中身を書かない（ADR 0016 判断2）

    def test_example_is_valid_json_in_the_expected_shape(self) -> None:
        data = json.loads(EXAMPLE)
        self.assertEqual(set(data), {"labels", "topics"})
        self.assertTrue(all(item["label"] in LABELS for item in data["labels"]))


if __name__ == "__main__":
    unittest.main()
