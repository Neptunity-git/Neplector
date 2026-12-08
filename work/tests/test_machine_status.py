"""管理画面の機械の様子（ADR 0054 判断3）。/proc と /sys の形をまねた架空のフォルダで確かめる。"""

import tempfile
import unittest
from pathlib import Path

from neplector.machine_status import Battery, Disk, read_machine


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class FullMachineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.proc, self.sys = self.root / "proc", self.root / "sys"
        write(self.proc, "loadavg", "0.04 0.02 0.00 1/220 23223\n")
        write(self.proc, "cpuinfo", "".join(f"processor\t: {n}\nmodel name\t: 架空の CPU\n\n" for n in range(4)))
        write(self.proc, "meminfo", "MemTotal:       32735856 kB\nMemFree:        31000000 kB\nMemAvailable:   31604832 kB\n")
        write(self.proc, "uptime", "66012.34 780000.00\n")
        power = "class/power_supply"
        write(self.sys, f"{power}/ADP0/type", "Mains\n")
        write(self.sys, f"{power}/ADP0/online", "1\n")
        write(self.sys, f"{power}/BAT0/type", "Battery\n")
        write(self.sys, f"{power}/BAT0/status", "Not charging\n")
        write(self.sys, f"{power}/BAT0/capacity", "93\n")
        write(self.sys, f"{power}/BAT0/energy_full", "39330000\n")
        write(self.sys, f"{power}/BAT0/energy_full_design", "45000000\n")
        write(self.sys, f"{power}/BAT0/cycle_count", "155\n")
        write(self.sys, f"{power}/BAT1/type", "Battery\n")
        write(self.sys, f"{power}/BAT1/charge_full", "3000\n")
        write(self.sys, f"{power}/BAT1/charge_full_design", "4000\n")
        thermal = "class/thermal"
        write(self.sys, f"{thermal}/thermal_zone0/type", "acpitz\n")
        write(self.sys, f"{thermal}/thermal_zone0/temp", "37000\n")
        write(self.sys, f"{thermal}/thermal_zone1/type", "broken\n")
        write(self.sys, f"{thermal}/thermal_zone1/temp", "abc\n")
        write(self.sys, f"{thermal}/thermal_zone2/type", "x86_pkg_temp\n")
        write(self.sys, f"{thermal}/thermal_zone2/temp", "42500\n")
        write(self.sys, f"{thermal}/thermal_zone10/type", "SEN4\n")
        write(self.sys, f"{thermal}/thermal_zone10/temp", "0\n")
        self.machine = read_machine(self.proc, self.sys, [self.root, self.root / "missing"])

    def test_load_cpus_memory_uptime(self) -> None:
        self.assertEqual(self.machine.load, (0.04, 0.02, 0.0))
        self.assertEqual(self.machine.cpus, 4)
        self.assertEqual(self.machine.memory_total, 32735856 * 1024)
        self.assertEqual(self.machine.memory_available, 31604832 * 1024)
        self.assertEqual(self.machine.uptime_seconds, 66012.34)

    def test_batteries(self) -> None:
        self.assertEqual(self.machine.batteries, [
            Battery(name="BAT0", capacity=93, status="Not charging", health=87.4, cycles=155),
            Battery(name="BAT1", capacity=None, status=None, health=75.0, cycles=None),
        ])

    def test_on_mains(self) -> None:
        self.assertIs(self.machine.on_mains, True)
        write(self.sys, "class/power_supply/ADP0/online", "0\n")
        self.assertIs(read_machine(self.proc, self.sys, []).on_mains, False)

    def test_temperatures_in_zone_order_without_unreadable_or_zero(self) -> None:
        self.assertEqual(self.machine.temperatures, [("acpitz", 37.0), ("x86_pkg_temp", 42.5)])

    def test_disks_skip_missing_paths(self) -> None:
        self.assertEqual(len(self.machine.disks), 1)
        disk = self.machine.disks[0]
        self.assertIsInstance(disk, Disk)
        self.assertEqual(disk.path, str(self.root))
        self.assertGreater(disk.total, 0)
        self.assertLessEqual(disk.used + disk.free, disk.total)

    def test_places_on_the_same_disk_show_once(self) -> None:
        inner = self.root / "data"
        inner.mkdir()
        machine = read_machine(self.proc, self.sys, [self.root, inner])
        self.assertEqual([disk.path for disk in machine.disks], [str(self.root)])


class EmptyMachineTest(unittest.TestCase):
    def test_nothing_readable_gives_empty_values(self) -> None:
        root = Path(tempfile.mkdtemp())
        machine = read_machine(root / "proc", root / "sys", [])
        self.assertEqual(machine.load, None)
        self.assertEqual(machine.cpus, None)
        self.assertEqual(machine.memory_total, None)
        self.assertEqual(machine.memory_available, None)
        self.assertEqual(machine.uptime_seconds, None)
        self.assertEqual(machine.batteries, [])
        self.assertEqual(machine.on_mains, None)
        self.assertEqual(machine.temperatures, [])
        self.assertEqual(machine.disks, [])

    def test_broken_files_do_not_raise(self) -> None:
        root = Path(tempfile.mkdtemp())
        write(root, "proc/loadavg", "garbage\n")
        write(root, "proc/meminfo", "MemTotal: lots\n")
        write(root, "proc/uptime", "\n")
        write(root, "sys/class/power_supply/BAT0/type", "Battery\n")
        write(root, "sys/class/power_supply/BAT0/capacity", "many\n")
        write(root, "sys/class/power_supply/BAT0/energy_full", "100\n")
        write(root, "sys/class/power_supply/BAT0/energy_full_design", "0\n")
        machine = read_machine(root / "proc", root / "sys", [])
        self.assertEqual(machine.load, None)
        self.assertEqual(machine.memory_total, None)
        self.assertEqual(machine.uptime_seconds, None)
        self.assertEqual(machine.batteries, [Battery(name="BAT0", capacity=None, status=None, health=None, cycles=None)])


if __name__ == "__main__":
    unittest.main()
