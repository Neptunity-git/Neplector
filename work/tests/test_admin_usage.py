"""管理画面の集計（ADR 0054 判断3・4）。API の問い合わせの記録から、人ごと・時間ごと・日ごとの量を出す。架空のデータだけを使う。"""

import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from neplector.admin_usage import Amount, amount_of, read_jsonl, recent, summarize

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 10, 3, 30, tzinfo=timezone.utc)   # 日本では 11月10日 12:30


def entry(at: str, user_id, path: str, status: int, rows=0, **extra) -> dict:
    return {"at": at, "prefix": "nep_abc" if user_id else None, "user_id": user_id, "path": path, "status": status,
            "rows": rows, "place": None, **extra}


E1 = entry("2026-11-10T03:10:00+00:00", "100", "/v1/tables/members", 200, 40, texts=0, bytes=1000)   # 今の1時間
E2 = entry("2026-11-10T03:20:00+00:00", "100", "/v1/texts?after=0", 200, 25, texts=25, bytes=5000)   # 今の1時間・本文
E3 = entry("2026-11-10T01:00:00+00:00", "100", "/v1/messages", 200, 10, texts=3)                      # 今日の10時。bytes が無い（古い記録）
E4 = entry("2026-11-09T14:00:00+00:00", "100", "/v1/tables/members", 200, 7, texts=0)                 # 日本では昨日の23時
E5 = entry("2026-11-09T16:00:00+00:00", "200", "/v1/tables/members", 200, 5, texts=0, bytes=300)      # 日本では今日の1時
E6 = entry("2026-11-10T03:15:00+00:00", "200", "/v1/tables/members", 403)                             # 止められていて断られた
E7 = entry("2026-11-10T03:16:00+00:00", None, "/v1/meta", 401)                                        # キーが無い
E8 = entry("2026-10-01T00:00:00+00:00", "300", "/v1/meta", 200, 9, texts=0)                           # 30日より前
ENTRIES = [E1, E2, E3, E4, E5, E6, E7, E8]


class ReadJsonlTest(unittest.TestCase):
    def test_reads_lines_and_skips_broken_ones(self) -> None:
        path = Path(tempfile.mkdtemp()) / "api-access.jsonl"
        path.write_text(json.dumps(E1) + "\n{oops\n[1, 2]\n\n" + json.dumps(E2) + "\n", encoding="utf-8")
        self.assertEqual(read_jsonl(path), [E1, E2])

    def test_a_line_with_broken_utf8_does_not_stop_the_rest(self) -> None:   # 書き込みの途中で切れた多バイト文字
        path = Path(tempfile.mkdtemp()) / "api-access.jsonl"
        cut = bytes([123, 34, 112, 34, 58, 34, 0xE3, 0x81])   # 日本語の文字が途中で切れた行
        nl = bytes([10])
        path.write_bytes(json.dumps(E1).encode() + nl + cut + nl + json.dumps(E2).encode() + nl)
        self.assertEqual(read_jsonl(path), [E1, E2])

    def test_naive_and_aware_times_can_be_mixed(self) -> None:   # 時差の無い行は UTC として、落ちずに並べる
        naive = entry("2026-11-10T03:25:00", "100", "/v1/meta", 200)
        self.assertEqual(recent([E1, naive, E2], 3), [naive, E2, E1])
        self.assertEqual(summarize([naive], NOW, JST)["100"].hour.requests, 1)

    def test_missing_file_is_empty(self) -> None:
        self.assertEqual(read_jsonl(Path(tempfile.mkdtemp()) / "none.jsonl"), [])


class AmountOfTest(unittest.TestCase):
    def test_texts_path_counts_only_texts(self) -> None:
        self.assertEqual(amount_of({"path": "/v1/texts?after=1", "rows": 5}), (0, 5))
        self.assertEqual(amount_of({"path": "/v1/texts", "rows": 5, "texts": 4}), (0, 4))

    def test_other_paths_count_rows_and_texts(self) -> None:
        self.assertEqual(amount_of({"path": "/v1/messages", "rows": 5, "texts": 2}), (5, 2))
        self.assertEqual(amount_of({"path": "/v1/tables/members", "rows": 7}), (7, 0))

    def test_missing_or_empty_numbers_are_zero(self) -> None:
        self.assertEqual(amount_of({"path": "/v1/meta"}), (0, 0))
        self.assertEqual(amount_of({"path": "/v1/tables/x", "rows": None, "texts": None}), (0, 0))


class SummarizeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.people = summarize(ENTRIES, NOW, JST)

    def test_everyone_with_an_id_is_listed(self) -> None:
        self.assertEqual(set(self.people), {"100", "200", "300"})
        self.assertEqual(self.people["100"].user_id, "100")

    def test_hour_and_today(self) -> None:
        person = self.people["100"]
        self.assertEqual(person.hour, Amount(rows=40, texts=25, bytes=6000, requests=2))
        self.assertEqual(person.today, Amount(rows=50, texts=28, bytes=6000, requests=3))

    def test_only_successful_requests_are_counted(self) -> None:
        person = self.people["200"]
        self.assertEqual(person.hour, Amount())
        self.assertEqual(person.today, Amount(rows=5, texts=0, bytes=300, requests=1))
        self.assertEqual(person.failures_today, 1)
        self.assertEqual(self.people["100"].failures_today, 0)

    def test_bytes_stay_none_when_no_entry_has_them(self) -> None:
        self.assertEqual(Amount().bytes, None)
        yesterday = self.people["100"].days[-2]
        self.assertEqual(yesterday, (date(2026, 11, 9), Amount(rows=7, texts=0, bytes=None, requests=1)))

    def test_days_cover_thirty_days_ending_today(self) -> None:
        days = self.people["100"].days
        self.assertEqual(len(days), 30)
        self.assertEqual(days[0][0], date(2026, 10, 12))
        self.assertEqual(days[-1], (date(2026, 11, 10), self.people["100"].today))
        self.assertEqual([day for day, _ in days], [date(2026, 10, 12) + timedelta(days=n) for n in range(30)])

    def test_days_can_be_shorter(self) -> None:
        days = summarize(ENTRIES, NOW, JST, days=2)["100"].days
        self.assertEqual([day for day, _ in days], [date(2026, 11, 9), date(2026, 11, 10)])

    def test_old_person_has_last_used_but_no_amounts(self) -> None:
        person = self.people["300"]
        self.assertEqual(person.today, Amount())
        self.assertTrue(all(amount == Amount() for _, amount in person.days))
        self.assertEqual(person.last_used, datetime(2026, 10, 1, 9, 0, tzinfo=JST))

    def test_last_used_is_the_latest_success_in_local_time(self) -> None:
        self.assertEqual(self.people["100"].last_used, datetime(2026, 11, 10, 12, 20, tzinfo=JST))
        self.assertEqual(self.people["100"].last_used.utcoffset(), timedelta(hours=9))
        self.assertEqual(self.people["200"].last_used, datetime(2026, 11, 10, 1, 0, tzinfo=JST))

    def test_person_with_only_failures_has_no_last_used(self) -> None:
        people = summarize([E6], NOW, JST)
        self.assertEqual(people["200"].last_used, None)
        self.assertEqual(people["200"].failures_today, 1)

    def test_broken_times_are_skipped(self) -> None:
        people = summarize([E1, entry("nope", "100", "/v1/meta", 200, 99)], NOW, JST)
        self.assertEqual(people["100"].today, Amount(rows=40, texts=0, bytes=1000, requests=1))

    def test_nothing_gives_nothing(self) -> None:
        self.assertEqual(summarize([], NOW, JST), {})


class RecentTest(unittest.TestCase):
    def test_newest_first_with_limit(self) -> None:
        self.assertEqual(recent(ENTRIES, limit=3), [E2, E7, E6])

    def test_all_when_limit_is_large(self) -> None:
        result = recent(ENTRIES, limit=100)
        self.assertEqual(len(result), 8)
        self.assertEqual(result[-1], E8)

    def test_later_line_first_when_times_are_equal(self) -> None:
        twin = entry(E1["at"], "200", "/v1/meta", 200, 1)
        self.assertEqual(recent([E1, twin], limit=10), [twin, E1])

    def test_broken_times_are_skipped(self) -> None:
        self.assertEqual(recent([{"at": "nope"}, {"kind": "place"}, E1], limit=10), [E1])

    def test_works_for_alerts_too(self) -> None:
        alerts = [{"at": "2026-11-10T01:00:00+00:00", "kind": "amount", "user_id": "100", "text": "a"},
                  {"at": "2026-11-10T02:00:00+00:00", "kind": "place", "user_id": "200", "text": "b"}]
        self.assertEqual(recent(alerts, limit=50), alerts[::-1])


if __name__ == "__main__":
    unittest.main()
