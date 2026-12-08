"""タスク 0020 の受け入れのテスト（Claude が書いた。実装担当は変えない）。時刻の仕事の判定（design/serve.md の1）。"""

import unittest
from datetime import datetime, timedelta, timezone

from neplector.schedule import is_due, last_slot

UTC = timezone.utc
JST = timezone(timedelta(hours=9))


def jst(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=JST)


class LastSlotTests(unittest.TestCase):
    def test_every_hour(self) -> None:
        self.assertEqual(last_slot(jst(1, 10, 50), 40, JST), jst(1, 10, 40))
        self.assertEqual(last_slot(jst(1, 10, 40), 40, JST), jst(1, 10, 40))        # ちょうどの時刻も含む
        self.assertEqual(last_slot(jst(1, 10, 39), 40, JST), jst(1, 9, 40))
        self.assertEqual(last_slot(jst(1, 0, 10), 40, JST), datetime(2026, 10, 31, 23, 40, tzinfo=JST))   # 日をまたぐ

    def test_given_hours(self) -> None:
        self.assertEqual(last_slot(jst(1, 21, 0), 40, JST, (10, 22)), jst(1, 10, 40))
        self.assertEqual(last_slot(jst(1, 22, 45), 40, JST, (10, 22)), jst(1, 22, 40))
        self.assertEqual(last_slot(jst(1, 3, 0), 40, JST, (4,)), datetime(2026, 10, 31, 4, 40, tzinfo=JST))   # 前の日の4時40分

    def test_hours_are_in_the_community_time(self) -> None:
        now = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)                                 # 日本の時刻で9時
        self.assertEqual(last_slot(now, 0, JST, (4,)), jst(1, 4, 0))
        self.assertEqual(last_slot(now, 0, UTC, (4,)), datetime(2026, 10, 31, 4, 0, tzinfo=UTC))

    def test_no_hours(self) -> None:
        self.assertIsNone(last_slot(jst(1, 10, 0), 40, JST, ()))

    def test_several_minutes(self) -> None:                                         # 毎時0分と30分（ADR 0029）
        self.assertEqual(last_slot(jst(1, 10, 29), (0, 30), JST), jst(1, 10, 0))
        self.assertEqual(last_slot(jst(1, 10, 30), (0, 30), JST), jst(1, 10, 30))
        self.assertEqual(last_slot(jst(1, 10, 59), (30, 0), JST), jst(1, 10, 30))      # 並びは問わない
        self.assertEqual(last_slot(jst(1, 0, 10), (0, 30), JST), jst(1, 0, 0))
        self.assertEqual(last_slot(jst(1, 3, 0), (0, 30), JST, (4,)), datetime(2026, 10, 31, 4, 30, tzinfo=JST))
        self.assertIsNone(last_slot(jst(1, 10, 0), (), JST))


class IsDueTests(unittest.TestCase):
    def test_never_run(self) -> None:
        self.assertTrue(is_due(jst(1, 10, 0), None, 40, JST))                       # 初めて起動したときは、すぐ動かす

    def test_every_hour(self) -> None:
        self.assertFalse(is_due(jst(1, 10, 59), jst(1, 10, 41), 40, JST))           # 10時40分の分は、もう動いた
        self.assertTrue(is_due(jst(1, 11, 40), jst(1, 10, 41), 40, JST))
        self.assertFalse(is_due(jst(1, 10, 40), jst(1, 10, 40), 40, JST))           # 動いた時刻とちょうど同じ
        self.assertTrue(is_due(jst(1, 10, 40), jst(1, 10, 39), 40, JST))

    def test_catch_up_runs_once(self) -> None:
        last = datetime(2026, 10, 28, 10, 41, tzinfo=JST)                         # 3日止まっていた
        self.assertTrue(is_due(jst(1, 10, 5), last, 40, JST, (4,)))
        self.assertFalse(is_due(jst(1, 10, 6), jst(1, 10, 5), 40, JST, (4,)))       # 1回動けば、次の4時40分まで動かない

    def test_given_hours(self) -> None:
        last = jst(1, 10, 41)
        self.assertFalse(is_due(jst(1, 21, 0), last, 40, JST, (10, 22)))
        self.assertTrue(is_due(jst(1, 22, 40), last, 40, JST, (10, 22)))

    def test_several_minutes(self) -> None:
        self.assertFalse(is_due(jst(1, 10, 29), jst(1, 10, 0), (0, 30), JST))
        self.assertTrue(is_due(jst(1, 10, 30), jst(1, 10, 0), (0, 30), JST))
        self.assertTrue(is_due(jst(1, 11, 5), jst(1, 10, 31), (0, 30), JST))

    def test_no_hours_is_never_due(self) -> None:
        self.assertFalse(is_due(jst(1, 10, 0), None, 40, JST, ()))

    def test_times_in_other_zones_compare_by_the_moment(self) -> None:
        last = datetime(2026, 11, 1, 1, 41, tzinfo=UTC)                             # 日本の時刻で10時41分
        self.assertFalse(is_due(jst(1, 10, 59), last, 40, JST))
        self.assertTrue(is_due(jst(1, 11, 40), last, 40, JST))


if __name__ == "__main__":
    unittest.main()
