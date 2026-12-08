"""管理画面の機械の様子（ADR 0054 判断3）。/proc と /sys のファイルを読む。sudo は要らない。読めない値は None にする（バッテリーの無い機械など）。"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


@dataclass
class Battery:
    name: str               # フォルダの名前（BAT0 など）
    capacity: int | None    # 残り（%）
    status: str | None      # "Charging"・"Not charging" など。ファイルの文字そのまま
    health: float | None    # 傷み具合（新品のときの何 %）。小数1けたに丸める
    cycles: int | None      # 充電の回数


@dataclass
class Disk:
    path: str     # 渡されたパスを str にしたもの
    total: int    # バイト
    used: int
    free: int


@dataclass
class Machine:
    load: tuple[float, float, float] | None
    cpus: int | None
    memory_total: int | None       # バイト
    memory_available: int | None   # バイト
    uptime_seconds: float | None
    batteries: list[Battery]
    on_mains: bool | None
    temperatures: list[tuple[str, float]]
    disks: list[Disk]


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _read_float(path: Path) -> float | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _read_load(proc: Path) -> tuple[float, float, float] | None:
    text = _read_text(proc / "loadavg")
    if text is None:
        return None
    parts = text.split()
    if len(parts) < 3:
        return None
    try:
        return (float(parts[0]), float(parts[1]), float(parts[2]))
    except ValueError:
        return None


def _read_cpus(proc: Path) -> int | None:
    text = _read_text(proc / "cpuinfo")
    if text is None:
        return None
    count = 0
    for line in text.splitlines():
        if line.strip().startswith("processor"):
            count += 1
    return count


def _read_meminfo(proc: Path) -> tuple[int | None, int | None]:
    text = _read_text(proc / "meminfo")
    if text is None:
        return None, None
    total = None
    available = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    total = int(parts[1]) * 1024
                except ValueError:
                    total = None
        elif line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    available = int(parts[1]) * 1024
                except ValueError:
                    available = None
    return total, available


def _read_uptime(proc: Path) -> float | None:
    text = _read_text(proc / "uptime")
    if text is None:
        return None
    parts = text.split()
    if not parts:
        return None
    try:
        return float(parts[0])
    except ValueError:
        return None


def _read_batteries(sys: Path) -> list[Battery]:
    batteries: list[Battery] = []
    power_dir = sys / "class" / "power_supply"
    if not power_dir.is_dir():
        return batteries
    for folder in sorted(power_dir.iterdir(), key=lambda p: p.name):
        if not folder.is_dir():
            continue
        type_text = _read_text(folder / "type")
        if type_text != "Battery":
            continue
        capacity = _read_int(folder / "capacity")
        status = _read_text(folder / "status")
        cycles = _read_int(folder / "cycle_count")
        # health: energy_full / energy_full_design or charge_full / charge_full_design
        full = _read_int(folder / "energy_full")
        full_design = _read_int(folder / "energy_full_design")
        if full is None or full_design is None:
            full = _read_int(folder / "charge_full")
            full_design = _read_int(folder / "charge_full_design")
        health: float | None = None
        if full is not None and full_design is not None and full_design != 0:
            health = round(full / full_design * 100, 1)
        batteries.append(Battery(
            name=folder.name,
            capacity=capacity,
            status=status,
            health=health,
            cycles=cycles,
        ))
    return batteries


def _read_on_mains(sys: Path) -> bool | None:
    power_dir = sys / "class" / "power_supply"
    if not power_dir.is_dir():
        return None
    has_mains = False
    any_online = False
    for folder in power_dir.iterdir():
        if not folder.is_dir():
            continue
        type_text = _read_text(folder / "type")
        if type_text != "Mains":
            continue
        has_mains = True
        online = _read_int(folder / "online")
        if online == 1:
            any_online = True
    if not has_mains:
        return None
    return any_online


def _read_temperatures(sys: Path) -> list[tuple[str, float]]:
    temperatures: list[tuple[str, float]] = []
    thermal_dir = sys / "class" / "thermal"
    if not thermal_dir.is_dir():
        return temperatures
    zone_pattern = re.compile(r"^thermal_zone(\d+)$")
    zones: list[tuple[int, Path]] = []
    for folder in thermal_dir.iterdir():
        if not folder.is_dir():
            continue
        m = zone_pattern.match(folder.name)
        if m:
            zones.append((int(m.group(1)), folder))
    zones.sort(key=lambda x: x[0])
    for _, folder in zones:
        type_text = _read_text(folder / "type")
        if type_text is None:
            continue
        temp = _read_int(folder / "temp")
        if temp is None or temp <= 0:
            continue
        temperatures.append((type_text, temp / 1000))
    return temperatures


def _read_disks(disks: Sequence[Path]) -> list[Disk]:
    """同じディスクの上にある場所（例：`/` と `/opt/neplector/data`）は、最初の1つだけを出す（`st_dev` で見分ける）。"""
    result: list[Disk] = []
    seen: set[int] = set()
    for path in disks:
        try:
            device = path.stat().st_dev
            usage = shutil.disk_usage(path)
        except (OSError, ValueError):
            continue
        if device in seen:
            continue
        seen.add(device)
        result.append(Disk(
            path=str(path),
            total=usage.total,
            used=usage.used,
            free=usage.free,
        ))
    return result


def read_machine(
    proc: Path = Path("/proc"),
    sys: Path = Path("/sys"),
    disks: Sequence[Path] = (Path("/"),),
) -> Machine:
    load = _read_load(proc)
    cpus = _read_cpus(proc)
    memory_total, memory_available = _read_meminfo(proc)
    uptime_seconds = _read_uptime(proc)
    batteries = _read_batteries(sys)
    on_mains = _read_on_mains(sys)
    temperatures = _read_temperatures(sys)
    disk_list = _read_disks(disks)
    return Machine(
        load=load,
        cpus=cpus,
        memory_total=memory_total,
        memory_available=memory_available,
        uptime_seconds=uptime_seconds,
        batteries=batteries,
        on_mains=on_mains,
        temperatures=temperatures,
        disks=disk_list,
    )
