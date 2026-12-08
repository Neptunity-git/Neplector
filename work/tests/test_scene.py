import json
import unittest
from datetime import datetime, timezone

from neplector.scene import (
    EventMention,
    TopicMention,
    parse_scene,
)
from neplector.transcript import Transcript

UTC = timezone.utc
T0 = datetime(2026, 9, 30, 0, 0, tzinfo=UTC)


def transcript() -> Transcript:
    return Transcript(
        text="m1 メンバーA 09:00: ラーメン食べた\nm2 メンバーB 09:05: いいね",
        pseudonym_to_user={"メンバーA": "uA", "メンバーB": "uB"},
        local_to_message={"m1": "id1", "m2": "id2"},
        local_to_author={"m1": "uA", "m2": "uB"},
    )


class ParseSceneTests(unittest.TestCase):
    def test_valid_scene(self) -> None:
        scene = parse_scene(
            {
                "mood": "lively",
                "topics": [{"name": " ラーメン ", "evidence": ["m1", "m2", "m1"]}],
                "events": [{"kind": "celebration", "evidence": ["m2"]}],
            },
            transcript(),
        )
        self.assertEqual(scene.mood, "lively")
        self.assertEqual(scene.message_ids, ("id1", "id2"))
        self.assertEqual(scene.topics, (TopicMention("ラーメン", ("id1", "id2")),))
        self.assertEqual(scene.events, (EventMention("celebration", ("id2",)),))

    def test_unknown_values_are_dropped_not_raised(self) -> None:
        scene = parse_scene(
            {
                "mood": "angry",  # 語彙に無い空気
                "topics": [
                    {"name": "ゲーム", "evidence": ["m9"]},  # 根拠が実在しない
                    {"name": "あ" * 30, "evidence": ["m1"]},  # 名前が長すぎる
                    {"name": "音楽", "evidence": ["m2"]},
                ],
                "events": [{"kind": "party", "evidence": ["m1"]}, {"kind": "welcome", "evidence": []}],
            },
            transcript(),
        )
        self.assertIsNone(scene.mood)
        self.assertEqual([t.name for t in scene.topics], ["音楽"])
        self.assertEqual(scene.events, ())

    def test_topics_are_limited_to_three_and_deduplicated(self) -> None:
        topics = [{"name": n, "evidence": ["m1"]} for n in ["a", "a", "b", "c", "d"]]
        scene = parse_scene({"topics": topics}, transcript())
        self.assertEqual([t.name for t in scene.topics], ["a", "b", "c"])

    def test_missing_or_broken_scene(self) -> None:
        for data in (None, "calm", [], {"topics": "x", "events": 3}):
            with self.subTest(data=data):
                scene = parse_scene(data, transcript())
                self.assertEqual((scene.mood, scene.topics, scene.events), (None, (), ()))
                self.assertEqual(scene.message_ids, ("id1", "id2"))


class TopicLedgerTests(unittest.TestCase):


    def test_canonical_follows_chains_and_stops_on_cycles(self) -> None:
        from neplector.topics import canonical

        self.assertEqual(canonical("a", {"a": "b", "b": "c"}), "c")
        self.assertEqual(canonical("x", {}), "x")
        self.assertIn(canonical("a", {"a": "b", "b": "a"}), {"a", "b"})

    def test_canonical_folds_everyday_names_into_one(self) -> None:
        from neplector.topics import EVERYDAY_TOPIC, canonical

        self.assertEqual(EVERYDAY_TOPIC, "日常の雑談")
        for name in ("日常の思い出", "日常生活", "日常の困りごと", "普段の食事", "日常の雑談"):
            self.assertEqual(canonical(name, {}), "日常の雑談")
        # 別名の表をたどってから見る：中身のはっきりした名前にまとめられていれば、そのまま
        self.assertEqual(canonical("日常の体調・疲労", {"日常の体調・疲労": "体調・健康"}), "体調・健康")
        self.assertEqual(canonical("つぶやき", {"つぶやき": "日常の思いつき"}), "日常の雑談")
        # まとめ先は、ほかの名前にまとめない
        self.assertEqual(canonical("日常の雑談", {"日常の雑談": "雑談"}), "日常の雑談")
        # 「非日常」と、ジャンルの「日常系」は除く
        self.assertEqual(canonical("非日常体験", {}), "非日常体験")
        self.assertEqual(canonical("日常系アニメ", {}), "日常系アニメ")

    def test_consolidate_uses_only_names_and_counts(self) -> None:
        from neplector.topics import consolidate

        prompts: list[str] = []

        def llm(prompt: str) -> str:
            prompts.append(prompt)
            return json.dumps(
                {
                    "groups": [
                        {"name": "料理", "members": ["食事と料理作り", "食事と関係", "料理"]},
                        {"name": "開発", "members": ["チーム開発プロジェクト", "ゲーム開発", "開発"]},
                        {"name": "ゲーム", "members": ["マイクラ", "パズドラ"]},
                        {"name": "", "members": ["映画鑑賞"]},
                    ]
                },
                ensure_ascii=False,
            )

        counts = {"食事と料理作り": 12, "食事と関係": 7, "料理": 3, "チーム開発プロジェクト": 4, "ゲーム開発": 2, "開発": 5,
                  "マイクラ": 6, "パズドラ": 3, "映画鑑賞": 9}
        aliases = consolidate(counts, llm, {"ごはん": "食事と関係"})
        # 一覧に無い名前（「ゲーム」）へのまとめは、大きなくくりなので捨てる
        self.assertEqual(
            aliases,
            {"食事と料理作り": "料理", "食事と関係": "料理", "チーム開発プロジェクト": "開発", "ゲーム開発": "開発", "ごはん": "料理"},
        )
        self.assertIn("食事と料理作り（12件）", prompts[0])

    def test_only_names_added_after_the_last_check_are_new(self) -> None:
        # 前回の整理で見た名前どうしは、もうまとめるか決めてある。新しい名前が無ければ整理しない（ADR 0040）
        from neplector.topics import unchecked_names

        self.assertEqual(unchecked_names({"料理": 3, "VR": 1}, None), ["VR", "料理"])   # 一度も整理していなければ全部
        checked = {"料理", "VR"}                                                         # 前回の整理で見た名前
        self.assertEqual(unchecked_names({"料理": 9, "VR": 1}, checked), [])         # 件数が変わっただけなら、新しくない
        self.assertEqual(unchecked_names({"料理": 9, "クレーンゲーム": 4}, checked), ["クレーンゲーム"])

    def test_consolidate_ignores_counts_copied_into_names(self) -> None:
        from neplector.topics import consolidate

        reply = json.dumps({"groups": [{"name": "アルバイト", "members": ["アルバイト（96件）", "バイト（51件）", "バイト・シフト"]}]}, ensure_ascii=False)
        aliases = consolidate({"アルバイト": 96, "バイト": 51, "バイト・シフト": 39}, lambda p: reply, {})
        self.assertEqual(aliases, {"バイト": "アルバイト", "バイト・シフト": "アルバイト"})

    def test_consolidate_reads_complete_groups_from_a_cut_off_reply(self) -> None:
        from neplector.topics import consolidate

        reply = '```json\n{"groups": [{"name": "アルバイト", "members": ["バイト", "アルバイト"]}, {"name": "Git", "members": ["Git講習会", "gi'
        aliases = consolidate({"アルバイト": 9, "バイト": 5, "Git講習会": 3, "git講習会": 2}, lambda p: reply, {})
        self.assertEqual(aliases, {"バイト": "アルバイト"})

    def test_consolidate_with_a_broken_reply_keeps_the_old_table(self) -> None:
        from neplector.topics import consolidate

        self.assertEqual(consolidate({"a": 1, "b": 2}, lambda p: "だめ", {"c": "a"}), {"c": "a"})
        self.assertEqual(consolidate({"a": 1}, lambda p: self.fail("呼ばない"), {}), {})


if __name__ == "__main__":
    unittest.main()
