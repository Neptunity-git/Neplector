"""タスク 0015 の受け入れのテスト（Claude が書いた。実装担当は変えない）。版2の印（ADR 0016）の返事の確かめ方。"""

from __future__ import annotations

import json
import unittest

from neplector.labeling import LabelResponseError, analyze_transcripts, parse_labels, parse_response
from neplector.reading import Label
from neplector.scene import Scene, TopicMention
from neplector.transcript import Transcript

# m1・m2 は文脈（参考）、m3〜m5 が読む発言
T = Transcript(
    text="m1 メンバーA 09:00: 前の話\nm2 メンバーB 09:01: 前の話の続き\nm3 メンバーA 12:00: カレーの作り方は？\n"
         "m4 メンバーB 12:01: 玉ねぎを炒めるよ\nm5 メンバーA 12:02: ありがとう",
    pseudonym_to_user={"メンバーA": "uA", "メンバーB": "uB"},
    local_to_message={"m1": "id1", "m2": "id2", "m3": "id3", "m4": "id4", "m5": "id5"},
    local_to_author={"m1": "uA", "m2": "uB", "m3": "uA", "m4": "uB", "m5": "uA"},
)


def labels_of(items, readable=None):
    return parse_labels({"labels": items}, T, readable)


class ParseLabelsTest(unittest.TestCase):
    def test_labels_without_targets(self):
        items = [{"message": "m3", "label": "question", "reason": "  メンバーAが尋ねた  "},
                 {"message": "m4", "label": "humor", "target_member": "メンバーA", "target_message": "m3"}]   # 相手を持たない印の相手は無視
        self.assertEqual(labels_of(items), [Label("id3", "question", None, None, "{user:uA}が尋ねた"),
                                            Label("id4", "humor", None, None, "")])

    def test_every_new_label_is_accepted(self):
        for label in ("proposal", "wish", "opinion", "humor", "share", "work", "progress", "learned",
                      "personal_news", "self_intro", "announcement", "decision"):
            with self.subTest(label=label):
                self.assertEqual(labels_of([{"message": "m3", "label": label}]), [Label("id3", label)])

    def test_old_labels_are_dropped(self):
        self.assertEqual(labels_of([{"message": "m3", "label": "livening"}, {"message": "m3", "label": "insight"}]), [])

    def test_member_targets_are_required(self):
        for label in ("gratitude", "celebration", "welcome"):
            with self.subTest(label=label):
                self.assertEqual(labels_of([{"message": "m5", "label": label, "target_member": "メンバーB"}]),
                                 [Label("id5", label, "uB")])
                self.assertEqual(labels_of([{"message": "m5", "label": label}]), [])                                 # 相手が無い
                self.assertEqual(labels_of([{"message": "m5", "label": label, "target_member": "メンバーC"}]), [])   # 会話にいない人
                self.assertEqual(labels_of([{"message": "m5", "label": label, "target_member": "メンバーA"}]), [])   # 自分

    def test_request_keeps_the_label_without_a_target(self):
        self.assertEqual(labels_of([{"message": "m3", "label": "request", "target_member": "メンバーB"}]), [Label("id3", "request", "uB")])
        self.assertEqual(labels_of([{"message": "m3", "label": "request"}]), [Label("id3", "request")])
        self.assertEqual(labels_of([{"message": "m3", "label": "request", "target_member": "メンバーA"}]), [Label("id3", "request")])

    def test_message_targets_are_required_for_agree_and_disagree(self):
        for label in ("agree", "disagree"):
            with self.subTest(label=label):
                self.assertEqual(labels_of([{"message": "m4", "label": label, "target_message": "m3"}]),
                                 [Label("id4", label, None, "id3")])
                self.assertEqual(labels_of([{"message": "m3", "label": label, "target_message": "m2"}]),
                                 [Label("id3", label, None, "id2")])                                                  # 文脈の発言も相手にできる
                self.assertEqual(labels_of([{"message": "m4", "label": label}]), [])
                self.assertEqual(labels_of([{"message": "m4", "label": label, "target_message": "m9"}]), [])
                self.assertEqual(labels_of([{"message": "m5", "label": label, "target_message": "m3"}]), [])         # 自分の発言

    def test_answer_keeps_the_label_without_a_target(self):
        self.assertEqual(labels_of([{"message": "m4", "label": "answer", "target_message": "m3"}]), [Label("id4", "answer", None, "id3")])
        self.assertEqual(labels_of([{"message": "m4", "label": "answer", "target_message": "m9"}]), [Label("id4", "answer")])
        self.assertEqual(labels_of([{"message": "m5", "label": "answer", "target_message": "m3"}]), [Label("id5", "answer")])

    def test_only_readable_messages_get_labels(self):
        readable = {"id3", "id4", "id5"}                         # 読む発言の、実際のメッセージ ID
        items = [{"message": "m2", "label": "question"}, {"message": "m3", "label": "question"}]
        self.assertEqual(labels_of(items, readable), [Label("id3", "question")])
        self.assertEqual(labels_of(items), [Label("id2", "question"), Label("id3", "question")])   # None なら全部

    def test_broken_items_and_duplicates(self):
        items = ["x", {"message": "m9", "label": "question"}, {"message": "m3", "label": "unknown"},
                 {"message": "m3", "label": "question", "reason": "first"}, {"message": "m3", "label": "question", "reason": "second"}]
        self.assertEqual(labels_of(items), [Label("id3", "question", None, None, "first")])

    def test_reason_is_cleaned(self):
        self.assertEqual(labels_of([{"message": "m3", "label": "question", "reason": "x" * 250}])[0].reason, "x" * 200)
        t = Transcript(text="", pseudonym_to_user={"メンバーA": "uA", "メンバーAB": "uAB"},
                       local_to_message={"m1": "id1"}, local_to_author={"m1": "uA"})
        self.assertEqual(parse_labels({"labels": [{"message": "m1", "label": "question", "reason": "メンバーABが言った"}]}, t)[0].reason,
                         "{user:uAB}が言った")


class ParseResponseTest(unittest.TestCase):
    def test_labels_and_topics(self):
        reply = json.dumps({"labels": [{"message": "m3", "label": "question"}],
                            "topics": [{"name": "料理", "evidence": ["m2", "m3", "m4"]}, {"name": "前の話", "evidence": ["m1"]}]},
                           ensure_ascii=False)
        labels, scene = parse_response(reply, T, {"id3", "id4", "id5"})
        self.assertEqual(labels, [Label("id3", "question")])
        # 話題は読む発言だけに絞る。根拠が残らない話題は捨てる。空気と出来事は読まない
        self.assertEqual(scene, Scene(None, ("id3", "id4", "id5"), (TopicMention("料理", ("id3", "id4")),), ()))

    def test_without_readable_everything_counts(self):
        labels, scene = parse_response('{"labels": []}', T)
        self.assertEqual(scene, Scene(None, ("id1", "id2", "id3", "id4", "id5"), (), ()))

    def test_code_block_and_broken_topics(self):
        labels, scene = parse_response('```json\n{"labels": [], "topics": "x"}\n```', T)
        self.assertEqual((labels, scene.topics), ([], ()))

    def test_unreadable_replies_raise(self):
        for reply in ("これは JSON ではない", "[]", '{"labels": "x"}', '{"topics": []}'):
            with self.subTest(reply=reply), self.assertRaises(LabelResponseError):
                parse_response(reply, T)


class AnalyzeTranscriptsTest(unittest.TestCase):
    def test_retry_readable_and_known_topics(self):
        replies = ["JSON ではない", '{"labels": [{"message": "m2", "label": "question"}, {"message": "m3", "label": "question"}], '
                                   '"topics": [{"name": "カレー", "evidence": ["m3"]}]}']
        prompts: list[str] = []

        def llm(prompt: str) -> str:
            prompts.append(prompt)
            return replies.pop(0)

        results, failures = analyze_transcripts([T], llm, ("料理",), readable={"id3", "id4", "id5"})
        self.assertEqual(failures, 0)
        self.assertEqual(results, [([Label("id3", "question")], Scene(None, ("id3", "id4", "id5"), (TopicMention("カレー", ("id3",)),), ()))])
        self.assertEqual(len(prompts), 2)
        self.assertIn("m3 から後の発言だけ", prompts[0])        # 最初の読む発言の番号を、依頼文で伝える
        self.assertIn("すでにある話題：料理。", prompts[0])

    def test_new_topics_are_passed_to_the_next_transcript(self):
        other = Transcript(text="m1 メンバーA 13:00: 次の話", pseudonym_to_user={"メンバーA": "uA"},
                           local_to_message={"m1": "id9"}, local_to_author={"m1": "uA"})
        replies = ['{"labels": [], "topics": [{"name": "カレー", "evidence": ["m3"]}]}', '{"labels": []}']
        prompts: list[str] = []

        def llm(prompt: str) -> str:
            prompts.append(prompt)
            return replies.pop(0)

        analyze_transcripts([T, other], llm, ("料理",), readable={"id3", "id9"})
        self.assertIn("すでにある話題：料理、カレー。", prompts[1])
        self.assertIn("m1 から後の発言だけ", prompts[1])

    def test_transcripts_with_nothing_to_read_are_skipped(self):
        prompts: list[str] = []
        results, failures = analyze_transcripts([T], lambda p: prompts.append(p) or '{"labels": []}', readable={"id99"})
        self.assertEqual((results, failures, prompts), ([], 0, []))

    def test_without_readable_every_message_is_read(self):
        prompts: list[str] = []
        results, failures = analyze_transcripts([T], lambda p: prompts.append(p) or '{"labels": []}')
        self.assertEqual(len(results), 1)
        self.assertNotIn("から後の発言だけ", prompts[0])

    def test_two_failures(self):
        replies = ["JSON ではない", "また JSON ではない"]
        results, failures = analyze_transcripts([T], lambda p: replies.pop(0))
        self.assertEqual((results, failures), ([], 1))


if __name__ == "__main__":
    unittest.main()
