"""管理画面のタブ・グラフ・表の部品（ADR 0056）。架空の値だけを使う。"""

import unittest
from datetime import date, datetime, timedelta, timezone

from neplector import admin_page as page

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 17, 3, 40, tzinfo=timezone.utc)   # 日本では 12:40


class ColorTest(unittest.TestCase):
    def test_colors_follow_the_id_not_the_rank(self):
        groups = page.groups_of(["10", "9", "200"], {"9": "架空のアリス"})
        self.assertEqual([(group.label, group.slot) for group in groups], [("架空のアリス", 1), ("10", 2), ("200", 3)])

    def test_the_ninth_person_and_after_are_folded_into_other(self):
        groups = page.groups_of([str(100 + n) for n in range(10)], {})
        self.assertEqual(len(groups), 9)
        self.assertEqual((groups[-1].slot, groups[-1].users), (0, ("108", "109")))
        self.assertIn("2人", groups[-1].label)
        self.assertIn("2個", page.groups_of([f"k{n:02}" for n in range(10)], {}, unit="個")[-1].label)

    def test_one_series_needs_no_legend(self):
        self.assertEqual(page.legend(page.groups_of(["1"], {})), "")
        self.assertIn("&lt;b&gt;", page.legend(page.groups_of(["1", "2"], {"1": "<b>"})))


class NumbersTest(unittest.TestCase):
    def test_nice_top(self):
        self.assertEqual([page.nice_top(v) for v in (0, 0.3, 4, 7, 10, 1500)], [1, 0.5, 5, 10, 10, 2000])

    def test_heat_classes(self):
        self.assertEqual(page.heat_classes(0), [])
        self.assertEqual(page.heat_classes(10), [(1, 1, 2), (2, 3, 4), (3, 5, 6), (4, 7, 8), (5, 9, 10)])
        self.assertEqual(page.heat_classes(2), [(3, 1, 1), (5, 2, 2)])   # 数の無い段は出さない

    def test_size(self):
        self.assertEqual([page.size(v) for v in (None, 512, 2048, 3 << 30)], ["—", "512B", "2.0KB", "3.0GB"])


class HourlyMachineTest(unittest.TestCase):
    def row(self, at, **values):
        return {"at": at.isoformat(), **values}

    def test_averages_each_local_hour_oldest_first(self):
        rows = [self.row(NOW - timedelta(minutes=30), load=1.0, memory_used=2, memory_total=8, temp_max=40.0, battery=80,
                         disks=[{"path": "/", "free": 100, "total": 200}]),
                self.row(NOW - timedelta(minutes=35), load=3.0, memory_used=6, memory_total=8, temp_max=None, battery=None,
                         disks=[{"path": "/", "free": 50, "total": 200}]),
                self.row(NOW - timedelta(hours=2), load=0.5),
                self.row(NOW - timedelta(days=8), load=9.0)]                       # 範囲の外
        times, hours = page.hourly_machine(rows, NOW, JST, hours=4)
        self.assertEqual([moment.hour for moment in times], [9, 10, 11, 12])
        self.assertEqual(hours[0], {})
        self.assertEqual(hours[1]["load"], 0.5)
        self.assertEqual(hours[2], {})
        self.assertEqual(hours[3], {"load": 2.0, "memory": 50.0, "temp": 40.0, "battery": 80, "disks": {"/": 75}})

    def test_broken_lines_are_skipped(self):
        times, hours = page.hourly_machine([{"at": "nope", "load": 1}, {"load": 1}, {"at": NOW.isoformat(), "load": "x"}], NOW, JST, hours=1)
        self.assertEqual(hours[0]["load"], None)


class ChartTest(unittest.TestCase):
    def test_columns_have_one_touch_area_per_column_with_escaped_tips(self):
        groups = page.groups_of(["1", "2"], {})
        svg = page.columns(["a", "b", "c"], groups, [[1, 2], [0, 0], [3, 0]], ["<a>", "b", "c"], {0}, "量")
        self.assertEqual(svg.count("class='hit'"), 3)
        self.assertIn("data-tip='&lt;a&gt;'", svg)
        self.assertEqual(svg.count("class='c1'") + svg.count("class='c2'"), 3)   # 0 の段は描かない

    def test_lines_break_where_the_record_is_missing(self):
        times = [datetime(2026, 11, 17, hour, tzinfo=JST) for hour in range(4)]
        svg = page.lines(times, [page.Group("負荷", 1, ())], [[1.0, None, 2.0, 3.0]], lambda v: f"{v:.1f}", "負荷")
        path = svg.split("class='line l1' d='")[1].split("'")[0]
        self.assertEqual(path.count("M"), 2)
        self.assertIn("記録なし", svg)

    def test_lines_without_any_record(self):
        self.assertIn("まだ記録がありません", page.lines([NOW], [page.Group("x", 1, ())], [[None]], str, "x"))

    def test_heatmap_cells_and_scale(self):
        svg, scale = page.heatmap([(date(2026, 11, 16), [0] * 23 + [10]), (date(2026, 11, 17), [5] + [0] * 23)], "数")
        self.assertEqual(svg.count("class='cell"), 48)
        self.assertIn("class='cell h5'", svg)
        self.assertIn("11/16 23時台：10回", svg)
        self.assertIn("9〜10回", scale)

    def test_table_keeps_sort_values_and_escapes(self):
        html = page.table(["名前", "数"], [[("&lt;x&gt;", "<x>"), ("1,000", 1000)]])
        self.assertIn("<th scope='col' data-sort>名前</th>", html)
        self.assertIn("<td data-v='&lt;x&gt;'>&lt;x&gt;</td>", html)
        self.assertIn("<td data-v='1000'>1,000</td>", html)

    def test_four_tabs_with_tabs_inside(self):   # ADR 0056 判断5
        html = page.tabs({"overview": "中身A", "analysis/kinds": "中身B"})
        for key in ("overview", "access", "machine", "analysis"):
            self.assertIn(f"href='#{key}'", html)
            self.assertIn(f"<section id='{key}' data-tab><h2>", html)   # JavaScript が動かなくても見出しがある
        for sub in ("access/people", "access/keys", "access/alerts", "access/requests", "machine/now", "machine/trends",
                    "analysis/amount", "analysis/kinds", "analysis/when"):
            self.assertIn(f"href='#{sub}'", html)
            self.assertIn(f"<div id='{sub.replace('/', '-')}' data-sub><h3 class='subhead'>", html)
        self.assertIn("中身A", html)
        self.assertIn("中身B</div>", html)


if __name__ == "__main__":
    unittest.main()
