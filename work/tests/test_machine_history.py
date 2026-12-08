"""機械の様子の記録（ADR 0056 判断3）。5分ごとに1行書き、7日より古い行は消し、推移のグラフのために読む。架空の値だけを使う。"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.machine_history import HISTORY_KEEP, history_path, read_history, record, snapshot
from neplector.machine_status import Battery, Disk, Machine

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 17, 3, 0, tzinfo=timezone.utc)
GB = 1024 ** 3

FULL = Machine(load=(0.5, 0.4, 0.3), cpus=4, memory_total=8 * GB, memory_available=2 * GB, uptime_seconds=1000.0,
               batteries=[Battery("BAT0", 80, "Charging", 95.0, 10), Battery("BAT1", 50, "Discharging", None, None)],
               on_mains=True, temperatures=[("acpitz", 45.0), ("x86_pkg_temp", 61.5)],
               disks=[Disk("/", 100, 60, 40), Disk("/mnt/backup", 200, 50, 150)])
EMPTY = Machine(load=None, cpus=None, memory_total=None, memory_available=None, uptime_seconds=None,
                batteries=[], on_mains=None, temperatures=[], disks=[])


def row(at: datetime, load: float = 0.1) -> dict:
    return {"at": at.isoformat(), "load": load}


def write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def lines_of(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class SnapshotTest(unittest.TestCase):
    def test_full_machine(self) -> None:
        self.assertEqual(snapshot(FULL, NOW), {
            "at": "2026-11-17T03:00:00+00:00", "load": 0.5, "cpus": 4, "memory_used": 6 * GB, "memory_total": 8 * GB,
            "disks": [{"path": "/", "free": 40, "total": 100}, {"path": "/mnt/backup", "free": 150, "total": 200}],
            "temp_max": 61.5, "battery": 80, "on_mains": True,
        })

    def test_empty_machine(self) -> None:
        self.assertEqual(snapshot(EMPTY, NOW), {
            "at": "2026-11-17T03:00:00+00:00", "load": None, "cpus": None, "memory_used": None, "memory_total": None,
            "disks": [], "temp_max": None, "battery": None, "on_mains": None,
        })

    def test_memory_needs_both_numbers(self) -> None:
        half = Machine(load=None, cpus=None, memory_total=8 * GB, memory_available=None, uptime_seconds=None,
                       batteries=[], on_mains=None, temperatures=[], disks=[])
        self.assertIsNone(snapshot(half, NOW)["memory_used"])
        self.assertEqual(snapshot(half, NOW)["memory_total"], 8 * GB)

    def test_time_is_written_in_utc_without_fractions(self) -> None:
        local = datetime(2026, 11, 17, 12, 0, 30, 123456, tzinfo=JST)
        self.assertEqual(snapshot(EMPTY, local)["at"], "2026-11-17T03:00:30+00:00")

    def test_can_be_written_as_json(self) -> None:
        self.assertEqual(json.loads(json.dumps(snapshot(FULL, NOW))), snapshot(FULL, NOW))


class HistoryPathTest(unittest.TestCase):
    def test_lives_in_the_admin_folder(self) -> None:
        self.assertEqual(history_path(Path("data")), Path("data") / "admin" / "machine-history.jsonl")

    def test_keeps_seven_days(self) -> None:
        self.assertEqual(HISTORY_KEEP, timedelta(days=7))


class RecordTest(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(tempfile.mkdtemp()) / "admin" / "machine-history.jsonl"

    def test_creates_the_file_and_folder(self) -> None:
        record(self.path, row(NOW), NOW)
        self.assertEqual(lines_of(self.path), [row(NOW)])

    def test_adds_to_the_end(self) -> None:
        earlier = NOW - timedelta(minutes=5)
        record(self.path, row(earlier, 0.1), earlier)
        record(self.path, row(NOW, 0.2), NOW)
        self.assertEqual(lines_of(self.path), [row(earlier, 0.1), row(NOW, 0.2)])

    def test_drops_lines_older_than_seven_days(self) -> None:
        old = NOW - timedelta(days=7, minutes=5)
        recent = NOW - timedelta(days=6, hours=23)
        write_lines(self.path, [json.dumps(row(old)), json.dumps(row(recent))])
        record(self.path, row(NOW), NOW)
        self.assertEqual(lines_of(self.path), [row(recent), row(NOW)])

    def test_keep_can_be_changed(self) -> None:
        write_lines(self.path, [json.dumps(row(NOW - timedelta(hours=2))), json.dumps(row(NOW - timedelta(minutes=30)))])
        record(self.path, row(NOW), NOW, keep=timedelta(hours=1))
        self.assertEqual(lines_of(self.path), [row(NOW - timedelta(minutes=30)), row(NOW)])

    def test_drops_broken_lines(self) -> None:
        write_lines(self.path, ["{oops", "[1, 2]", json.dumps({"load": 1.0}), json.dumps({"at": "nope"}), json.dumps(row(NOW - timedelta(minutes=5)))])
        record(self.path, row(NOW), NOW)
        self.assertEqual(lines_of(self.path), [row(NOW - timedelta(minutes=5)), row(NOW)])

    def test_naive_time_is_utc(self) -> None:
        naive = {"at": (NOW - timedelta(minutes=5)).replace(tzinfo=None).isoformat(), "load": 0.3}
        write_lines(self.path, [json.dumps(naive)])
        record(self.path, row(NOW), NOW)
        self.assertEqual(lines_of(self.path), [naive, row(NOW)])

    def test_leaves_no_other_files(self) -> None:   # 書きかけのファイルを残さない
        record(self.path, row(NOW), NOW)
        record(self.path, row(NOW + timedelta(minutes=5)), NOW + timedelta(minutes=5))
        self.assertEqual(sorted(item.name for item in self.path.parent.iterdir()), ["machine-history.jsonl"])

    def test_writes_one_line_per_row(self) -> None:
        record(self.path, snapshot(FULL, NOW), NOW)
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 1)


class ReadHistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(tempfile.mkdtemp()) / "machine-history.jsonl"

    def test_missing_file_is_empty(self) -> None:
        self.assertEqual(read_history(self.path, NOW), [])

    def test_oldest_first_within_seven_days(self) -> None:
        a = row(NOW - timedelta(minutes=5), 0.1)
        b = row(NOW - timedelta(days=1), 0.2)
        old = row(NOW - timedelta(days=8), 0.3)
        write_lines(self.path, [json.dumps(a), json.dumps(old), json.dumps(b)])
        self.assertEqual(read_history(self.path, NOW), [b, a])

    def test_keep_can_be_changed(self) -> None:
        a = row(NOW - timedelta(minutes=5))
        b = row(NOW - timedelta(hours=3))
        write_lines(self.path, [json.dumps(b), json.dumps(a)])
        self.assertEqual(read_history(self.path, NOW, keep=timedelta(hours=1)), [a])

    def test_skips_broken_lines(self) -> None:
        a = row(NOW - timedelta(minutes=5))
        write_lines(self.path, ["{oops", json.dumps({"at": 5}), json.dumps({"load": 1}), json.dumps(a), "[1]"])
        self.assertEqual(read_history(self.path, NOW), [a])

    def test_naive_and_aware_times_can_be_mixed(self) -> None:
        naive = {"at": (NOW - timedelta(minutes=10)).replace(tzinfo=None).isoformat(), "load": 0.3}
        aware = row((NOW - timedelta(minutes=20)).astimezone(JST))
        write_lines(self.path, [json.dumps(naive), json.dumps(aware)])
        self.assertEqual(read_history(self.path, NOW), [aware, naive])

    def test_reads_what_record_wrote(self) -> None:
        record(self.path, snapshot(FULL, NOW), NOW)
        self.assertEqual(read_history(self.path, NOW), [snapshot(FULL, NOW)])


if __name__ == "__main__":
    unittest.main()
