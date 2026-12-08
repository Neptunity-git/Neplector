"""管理画面のグラフの集計（ADR 0056 判断1）。今日の時間ごとの量と、日付×時刻の問い合わせの数。架空のデータだけを使う。"""

import unittest
from datetime import date, datetime, timedelta, timezone

from neplector.admin_usage import Amount, heatmap, hourly_today, kind_of

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 10, 3, 30, tzinfo=timezone.utc)   # 日本では 11月10日 12:30


def entry(at: str, user_id, path: str, status: int, rows=0, **extra) -> dict:
    return {"at": at, "prefix": "nep_abc" if user_id else None, "user_id": user_id, "path": path, "status": status,
            "rows": rows, "place": None, **extra}


E1 = entry("2026-11-10T03:10:00+00:00", "100", "/v1/tables/members", 200, 40, texts=0, bytes=1000)   # 今日の12時
E2 = entry("2026-11-10T03:20:00+00:00", "100", "/v1/texts?after=0", 200, 25, texts=25, bytes=5000)   # 今日の12時・本文
E3 = entry("2026-11-10T01:00:00+00:00", "100", "/v1/messages", 200, 10, texts=3)                      # 今日の10時。bytes が無い
E4 = entry("2026-11-09T14:00:00+00:00", "100", "/v1/tables/members", 200, 7, texts=0)                 # 日本では昨日の23時
E5 = entry("2026-11-09T16:00:00+00:00", "200", "/v1/tables/members", 200, 5, texts=0, bytes=300)      # 日本では今日の1時
E6 = entry("2026-11-10T03:15:00+00:00", "200", "/v1/tables/members", 403)                             # 今日の12時・断られた
E7 = entry("2026-11-10T03:16:00+00:00", None, "/v1/meta", 401)                                        # 今日の12時・キーが無い
E8 = entry("2026-10-01T00:00:00+00:00", "300", "/v1/meta", 200, 9, texts=0)                           # 30日より前
ENTRIES = [E1, E2, E3, E4, E5, E6, E7, E8]


class HourlyTodayTest(unittest.TestCase):
    def test_people_with_24_hours_each(self) -> None:
        result = hourly_today(ENTRIES, NOW, JST)
        self.assertEqual(set(result), {"100", "200"})   # 300 は今日使っていない。キーの無い行は人に入らない
        self.assertEqual([len(hours) for hours in result.values()], [24, 24])

    def test_amounts_go_to_their_local_hour(self) -> None:
        result = hourly_today(ENTRIES, NOW, JST)
        self.assertEqual(result["100"][12], Amount(rows=40, texts=25, bytes=6000, requests=2))
        self.assertEqual(result["100"][10], Amount(rows=10, texts=3, bytes=None, requests=1))
        self.assertEqual(result["100"][23], Amount())   # 昨日の23時（E4）は入らない
        self.assertEqual(result["200"][1], Amount(rows=5, texts=0, bytes=300, requests=1))
        self.assertEqual(result["200"][12], Amount())   # 断られた問い合わせ（E6）は量に入らない

    def test_hours_are_separate_objects(self) -> None:
        hours = hourly_today(ENTRIES, NOW, JST)["100"]
        hours[0].rows += 1
        self.assertEqual(hours[1], Amount())

    def test_a_person_with_only_failures_today_is_left_out(self) -> None:
        self.assertEqual(hourly_today([E6, E7], NOW, JST), {})

    def test_lines_after_today_are_left_out(self) -> None:
        tomorrow = entry("2026-11-10T15:30:00+00:00", "100", "/v1/meta", 200, 3)   # 日本では明日の0時半
        self.assertEqual(hourly_today([tomorrow], NOW, JST), {})

    def test_naive_time_is_utc_and_broken_time_is_skipped(self) -> None:
        naive = entry("2026-11-10T02:00:00", "100", "/v1/meta", 200, 4)   # UTC の2時 = 日本の11時
        broken = entry("not a time", "100", "/v1/meta", 200, 99)
        missing = {"user_id": "100", "path": "/v1/meta", "status": 200, "rows": 99}
        result = hourly_today([naive, broken, missing], NOW, JST)
        self.assertEqual(result["100"][11], Amount(rows=4, requests=1))
        self.assertEqual(sum(hour.rows for hour in result["100"]), 4)


class HeatmapTest(unittest.TestCase):
    def test_thirty_days_oldest_first(self) -> None:
        result = heatmap(ENTRIES, NOW, JST)
        self.assertEqual(len(result), 30)
        self.assertEqual(result[0][0], date(2026, 10, 12))
        self.assertEqual(result[-1][0], date(2026, 11, 10))
        self.assertTrue(all(len(hours) == 24 for _, hours in result))

    def test_counts_every_request_by_local_date_and_hour(self) -> None:
        result = dict(heatmap(ENTRIES, NOW, JST))
        today = result[date(2026, 11, 10)]
        self.assertEqual(today[12], 4)   # E1・E2・E6（断られた）・E7（キーが無い）
        self.assertEqual(today[10], 1)
        self.assertEqual(today[1], 1)
        self.assertEqual(result[date(2026, 11, 9)][23], 1)
        self.assertEqual(sum(sum(hours) for hours in result.values()), 7)   # E8 は30日より前

    def test_days_can_be_changed(self) -> None:
        result = heatmap(ENTRIES, NOW, JST, days=2)
        self.assertEqual([day for day, _ in result], [date(2026, 11, 9), date(2026, 11, 10)])

    def test_no_entries_gives_zeros(self) -> None:
        result = heatmap([], NOW, JST, days=3)
        self.assertEqual(result, [(date(2026, 11, 8), [0] * 24), (date(2026, 11, 9), [0] * 24), (date(2026, 11, 10), [0] * 24)])

    def test_broken_and_future_times_are_skipped(self) -> None:
        broken = entry("yesterday", "100", "/v1/meta", 200)
        tomorrow = entry("2026-11-10T15:30:00+00:00", "100", "/v1/meta", 200)
        naive = entry("2026-11-10T02:00:00", None, "/v1/meta", 401)   # UTC として日本の11時
        result = dict(heatmap([broken, tomorrow, naive], NOW, JST))
        self.assertEqual(sum(sum(hours) for hours in result.values()), 1)
        self.assertEqual(result[date(2026, 11, 10)][11], 1)


class KindOfTest(unittest.TestCase):   # ADR 0056 判断5（Claude が足した。タスク 0033 の後）
    def test_tables_are_split_by_name(self):
        self.assertEqual(kind_of("/v1/tables/members?limit=10&offset=0"), "表 members")
        self.assertEqual(kind_of("/v1/tables"), "表の一覧")

    def test_other_windows(self):
        self.assertEqual([kind_of(path) for path in ("/v1/meta", "/v1/texts?ids=1,2", "/v1/messages?ids=1", "/v1/changes?after=3&wait=20", "/v1/forget")],
                         ["説明（meta）", "本文", "発言のまとめ", "変わったこと", "忘れるもの"])

    def test_unknown_paths_are_folded(self):
        self.assertEqual({kind_of(path) for path in ("/", "/v2/meta", "/v1/nope", "/v1/tables/a/b", "")}, {"そのほかの道"})


if __name__ == "__main__":
    unittest.main()
