"""管理画面のタブ・グラフ・表の部品（ADR 0056）。グラフは機械の中で SVG（図をタグで書く形式）に組み立てて HTML に入れる。

- 外の部品は読まない。色・太さは STYLE のクラスで付ける（CSP が style= の属性を断るため）
- どのグラフにも「表で見る」を付ける（色だけ・触れたときだけで値を伝えない）
- グラフに触れる・指でたたく・Tab で選ぶと、グラフの下の1行に値が出る（DASHBOARD_JS）
- 人ごとの色は、人の ID の順に決まった8色を割り当てる（9人目からは「その他」の灰色にまとめる）
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo

SLOTS = 8          # 人ごとの色の数（dataviz の検証済みの8色）
WIDTH = 400        # SVG の横幅（viewBox の単位）。画面の幅に合わせて伸び縮みする
FONT = 14          # SVG の文字の大きさ（viewBox の単位）
PROMPT = "グラフに触れると、ここに値が出ます"


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def size(value: object) -> str:
    """バイトを読みやすく（1.5KB など）。数でなければ —。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:,.0f}{unit}" if unit == "B" else f"{amount:,.1f}{unit}"
        amount /= 1024
    return "—"


def number(value: float) -> str:
    """目盛りの数。1万からは K で短く。"""
    if abs(value) >= 10000:
        return f"{value / 1000:g}K"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:g}"


def nice_top(value: float) -> float:
    """value 以上の、きりのよい数（1・2・5 の10倍ずつ）。"""
    if value <= 0:
        return 1
    scale = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 5, 10):
        if value <= step * scale + 1e-9:
            return step * scale
    return 10 * scale


# ---- 人ごとの色 ----

@dataclass
class Group:
    """グラフの1本（1色）。ふつうは1人。9人目からは「その他」にまとめる。"""
    label: str
    slot: int               # 1〜8。0 は「その他」の灰色
    users: tuple[str, ...]


def groups_of(users: list[str], names: dict[str, str], unit: str = "人") -> list[Group]:
    """ID の順に色を割り当てる（並べ替えや絞り込みで色が入れ替わらないように、順位ではなく ID で決める）。
    ID は人の ID か、キーの先頭（unit は「その他」に付ける数え方）。"""
    ordered = sorted(set(users), key=lambda user: (len(user), user))
    result = [Group(names.get(user) or user, index + 1, (user,)) for index, user in enumerate(ordered[:SLOTS])]
    if len(ordered) > SLOTS:
        result.append(Group(f"その他（{len(ordered) - SLOTS}{unit}）", 0, tuple(ordered[SLOTS:])))
    return result


def legend(groups: list[Group], line: bool = False) -> str:
    if len(groups) < 2:
        return ""
    mark = "line" if line else "box"
    return "<ul class='legend'>" + "".join(f"<li><span class='key {mark} k{group.slot}'></span>{esc(group.label)}</li>" for group in groups) + "</ul>"


# ---- 表 ----

Cell = tuple[str, object]   # （表に出す HTML（エスケープ済み）, 並べ替えに使う値）


def table(head: list[str], rows: list[list[Cell]], sortable: bool = True, caption: str = "") -> str:
    """列の見出しを押すと並べ替わる表（sortable のとき）。"""
    mark = " data-sort" if sortable else ""
    heads = "".join(f"<th scope='col'{mark}>{esc(name)}</th>" for name in head)
    body = "".join("<tr>" + "".join(f"<td data-v='{esc(value)}'>{shown}</td>" for shown, value in row) + "</tr>" for row in rows)
    cap = f"<caption>{esc(caption)}</caption>" if caption else ""
    return f"<div class='scroll'><table>{cap}<thead><tr>{heads}</tr></thead><tbody>{body}</tbody></table></div>"


def as_table(inner: str) -> str:
    return f"<details><summary>表で見る</summary>{inner}</details>"


def figure(title: str, svg: str, note: str = "", legend_html: str = "", table_html: str = "") -> str:
    """グラフ1つ。見出し・凡例・図・値の出る1行・表。"""
    sub = f"<p class='note'>{esc(note)}</p>" if note else ""
    return (f"<figure class='chart'><figcaption><h3>{esc(title)}</h3>{sub}</figcaption>{legend_html}{svg}"
            f"<p class='readout' aria-live='polite'>{PROMPT}</p>{as_table(table_html) if table_html else ''}</figure>")


def _svg(height: float, body: str, label: str) -> str:
    return (f"<svg viewBox='0 0 {WIDTH} {height:.0f}' role='img' aria-label='{esc(label)}' font-size='{FONT}'>"
            f"{body}</svg>")


def _top_rounded(x: float, y: float, w: float, h: float, r: float = 3) -> str:
    """上の角だけ丸い棒（下は目盛りの線に付く）。"""
    r = min(r, w / 2, h)
    return f"M{x:.1f},{y + h:.1f}V{y + r:.1f}Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f}H{x + w - r:.1f}Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f}V{y + h:.1f}Z"


def _y_axis(left: float, right: float, top: float, bottom: float, low: float, high: float, fmt=number) -> str:
    """横の目盛りの線を3本（下・真ん中・上）と、その数。"""
    parts = []
    for value in (low, (low + high) / 2, high):
        y = bottom - (value - low) / (high - low) * (bottom - top)
        cls = "axis" if value == low else "grid"
        parts.append(f"<line class='{cls}' x1='{left}' x2='{right}' y1='{y:.1f}' y2='{y:.1f}'/>"
                     f"<text class='tick' x='{left - 4}' y='{y + 4:.1f}' text-anchor='end'>{esc(fmt(value))}</text>")
    return "".join(parts)


# ---- 積み上げの縦棒（30日の量・今日の時間ごと） ----

def columns(labels: list[str], groups: list[Group], values: list[list[float]], tips: list[str], label_at: set[int],
            title: str, height: float = 170) -> str:
    """values[i][j] は、i 番目の列の j 番目の Group の量。tips[i] は、i 番目の列に触れたときに出す文。label_at は、下に名前を書く列。"""
    left, right, top, bottom = 48, WIDTH - 4, 8, height - 22
    totals = [sum(column) for column in values]
    high = nice_top(max(totals + [0]))
    band = (right - left) / max(len(labels), 1)
    bar = min(24, band - 2)
    body = [_y_axis(left, right, top, bottom, 0, high)]
    for i, column in enumerate(values):
        x = left + i * band + (band - bar) / 2
        y = bottom
        drawn = [(j, value) for j, value in enumerate(column) if value > 0]
        for n, (j, value) in enumerate(drawn):
            h = value / high * (bottom - top)
            gap = 2 if n > 0 else 0                # 下の段との間に、背景の色の2のすき間
            seg = max(h - gap, 0.6)
            y -= h
            last = n == len(drawn) - 1
            shape = _top_rounded(x, y, bar, seg) if last else f"M{x:.1f},{y + seg:.1f}V{y:.1f}H{x + bar:.1f}V{y + seg:.1f}Z"
            body.append(f"<path class='c{groups[j].slot}' d='{shape}'/>")
        body.append(f"<rect class='hit' x='{left + i * band:.1f}' y='{top}' width='{band:.1f}' height='{bottom - top}' tabindex='0' data-tip='{esc(tips[i])}'/>")
        if i in label_at:
            body.append(f"<text class='tick' x='{left + (i + 0.5) * band:.1f}' y='{height - 5}' text-anchor='middle'>{esc(labels[i])}</text>")
    return _svg(height, "".join(body), title)


# ---- 横棒（人ごとの今日の量） ----

def hbars(rows: list[tuple[str, int, str]]) -> str:
    """（名前, 量, 量の文）を、量の多い順に。棒は1色（人の区別は名前でする）。"""
    if not rows:
        return "<p class='note'>今日はまだ誰も使っていません</p>"
    peak = max(value for _, value, _ in rows) or 1
    items = []
    for name, value, text in sorted(rows, key=lambda row: -row[1]):
        width = max(value / peak * 100, 0.8 if value else 0)
        items.append(f"<li><span class='who'>{esc(name)}</span><svg viewBox='0 0 100 8' preserveAspectRatio='none' aria-hidden='true'>"
                     f"<rect class='track' width='100' height='8' rx='2'/><rect class='c1' width='{width:.1f}' height='8' rx='2'/></svg>"
                     f"<span class='num'>{esc(text)}</span></li>")
    return "<ul class='hbars'>" + "".join(items) + "</ul>"


# ---- ヒートマップ（日付×時刻の問い合わせの数） ----

def heat_classes(peak: int) -> list[tuple[int, int, int]]:
    """色の濃さ5段の（段, いくつから, いくつまで）。数の無い段は除く。"""
    result, low = [], 1
    for step in range(1, 6):
        high = peak * step // 5
        if high >= low:
            result.append((step, low, high))
            low = high + 1
    return result


def heatmap(rows: list[tuple[date, list[int]]], title: str) -> tuple[str, str]:
    """（図, 凡例）。行が日付（上が古い）、列が時刻。"""
    peak = max([max(hours) for _, hours in rows] + [0])
    classes = heat_classes(peak)

    def step_of(value: int) -> int:
        return next((step for step, _, high in classes if value <= high), 0) if value else 0

    left, top, cell_h = 44, 18, 11
    cell_w = (WIDTH - left - 2) / 24
    height = top + cell_h * len(rows) + 2
    body = [f"<text class='tick' x='{left + (hour + 0.5) * cell_w:.1f}' y='13' text-anchor='middle'>{hour}時</text>" for hour in (0, 6, 12, 18)]
    for r, (day, hours) in enumerate(rows):
        y = top + r * cell_h
        if (len(rows) - 1 - r) % 7 == 0:
            body.append(f"<text class='tick' x='{left - 4}' y='{y + cell_h - 2:.1f}' text-anchor='end'>{day.strftime('%m/%d')}</text>")
        for hour, value in enumerate(hours):
            tip = f"{day.strftime('%m/%d')} {hour}時台：{value:,}回"
            body.append(f"<rect class='cell h{step_of(value)}' x='{left + hour * cell_w + 1:.1f}' y='{y + 1:.1f}' width='{cell_w - 2:.1f}' "
                        f"height='{cell_h - 2}' rx='1.5' data-tip='{esc(tip)}'/>")
    scale = "".join(f"<li><span class='key box h{step}'></span>{low:,}" + (f"〜{high:,}" if high != low else "") + "回</li>"
                    for step, low, high in classes)
    legend_html = "<ul class='legend'><li><span class='key box h0'></span>0回</li>" + scale + "</ul>"
    return _svg(height, "".join(body), title), legend_html


# ---- 折れ線（機械の様子の推移） ----

def lines(times: list[datetime], groups: list[Group], values: list[list[float | None]], fmt, title: str,
          low: float | None = 0, high: float | None = None, mark: tuple[float, str] | None = None, height: float = 130) -> str:
    """values[j][i] は、j 番目の Group の i 番目の時刻の値（None は記録が無い。線を切る）。
    low・high を None にすると、値に合わせて決める。mark は（値, 文）の横の目印の線（CPU の数など）。"""
    left, right, top, bottom = 48, WIDTH - 4, 8, height - 22
    present = [value for series in values for value in series if value is not None]
    if not present:
        return "<p class='note'>まだ記録がありません</p>"
    if mark:
        present.append(mark[0])
    if low is None:
        low = math.floor(min(present) / 5) * 5
    if high is None:
        high = low + nice_top(max(max(present) - low, 1))
    span = (high - low) or 1
    step = (right - left) / max(len(times) - 1, 1)

    def at(i: int, value: float) -> tuple[float, float]:
        return left + i * step, bottom - (min(max(value, low), high) - low) / span * (bottom - top)

    body = [_y_axis(left, right, top, bottom, low, high, fmt)]
    if mark:
        _, y = at(0, mark[0])
        body.append(f"<line class='axis' x1='{left}' x2='{right}' y1='{y:.1f}' y2='{y:.1f}'/>"
                    f"<text class='tick' x='{right}' y='{y - 3:.1f}' text-anchor='end'>{esc(mark[1])}</text>")
    for i, moment in enumerate(times):
        if moment.hour == 0:
            x, _ = at(i, low)
            body.append(f"<text class='tick' x='{x:.1f}' y='{height - 5}' text-anchor='middle'>{moment.strftime('%m/%d')}</text>")
    for group, series in zip(groups, values):
        path, pen = [], "M"
        for i, value in enumerate(series):
            if value is None:
                pen = "M"
                continue
            x, y = at(i, value)
            path.append(f"{pen}{x:.1f},{y:.1f}")
            pen = "L"
        body.append(f"<path class='line l{group.slot}' d='{''.join(path)}'/>")
        last = next(((i, value) for i, value in reversed(list(enumerate(series))) if value is not None), None)
        if last:
            x, y = at(*last)
            body.append(f"<circle class='dot c{group.slot}' cx='{x:.1f}' cy='{y:.1f}' r='4'/>")
    for i, moment in enumerate(times):   # 触れる場所は、時刻ごとの縦の帯（線そのものに当てなくてよい）
        parts = [f"{group.label} {fmt(series[i])}" for group, series in zip(groups, values) if series[i] is not None]
        tip = f"{moment.strftime('%m/%d %H')}時台：" + ("・".join(parts) if parts else "記録なし")
        body.append(f"<rect class='hit' x='{left + (i - 0.5) * step:.1f}' y='{top}' width='{step:.2f}' height='{bottom - top}' data-tip='{esc(tip)}'/>")
    return _svg(height, "".join(body), title)


def hourly_machine(rows: list[dict], now: datetime, tz: tzinfo, hours: int = 168) -> tuple[list[datetime], list[dict]]:
    """機械の記録（5分ごと）を、1時間ごとの平均にする。（各時の始まり, その時の平均）を、古い時が先に hours 個。
    平均：load・memory（使っている %）・temp・battery・disks（場所 → 空きのバイト）。記録の無い時は空の辞書。"""
    end = now.astimezone(tz).replace(minute=0, second=0, microsecond=0)
    starts = [end - timedelta(hours=back) for back in range(hours - 1, -1, -1)]
    buckets: dict[datetime, list[dict]] = {start: [] for start in starts}
    for row in rows:
        try:
            moment = datetime.fromisoformat(str(row.get("at")))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        key = moment.astimezone(tz).replace(minute=0, second=0, microsecond=0)
        if key in buckets:
            buckets[key].append(row)

    def mean(items: list[float]) -> float | None:
        return sum(items) / len(items) if items else None

    def nums(items: list[dict], name: str) -> list[float]:
        return [item[name] for item in items if isinstance(item.get(name), (int, float)) and not isinstance(item.get(name), bool)]

    result = []
    for start in starts:
        items = buckets[start]
        if not items:
            result.append({})
            continue
        memory = [item["memory_used"] / item["memory_total"] * 100 for item in items
                  if isinstance(item.get("memory_used"), int) and isinstance(item.get("memory_total"), int) and item["memory_total"] > 0]
        disks: dict[str, list[float]] = {}
        for item in items:
            for disk in item.get("disks") or []:
                if isinstance(disk, dict) and isinstance(disk.get("free"), int):
                    disks.setdefault(str(disk.get("path")), []).append(disk["free"])
        result.append({"load": mean(nums(items, "load")), "memory": mean(memory), "temp": mean(nums(items, "temp_max")),
                       "battery": mean(nums(items, "battery")), "disks": {path: mean(values) for path, values in disks.items()}})
    return starts, result


# ---- ページ全体 ----

TABS = (
    ("overview", "概要", ()),
    ("access", "アクセス制御", (("people", "人ごと"), ("keys", "キー"), ("alerts", "知らせ"), ("requests", "問い合わせ"))),
    ("machine", "マシン", (("now", "今"), ("trends", "推移"))),
    ("analysis", "分析", (("amount", "量"), ("kinds", "情報の種類"), ("when", "いつ"))),
)


def tabs(sections: dict[str, str]) -> str:
    """大きなタブ4つと、その中の小さなタブ（ADR 0056 判断5）。sections の鍵は "overview" や "access/people"。
    住所の # に「大きなタブ/小さなタブ」を書いて覚える。JavaScript が動かないときは、全部が見出し付きで縦に並ぶ。"""
    nav = "".join(f"<a href='#{key}'>{esc(name)}</a>" for key, name, _ in TABS)
    body = []
    for key, name, subs in TABS:
        if not subs:
            body.append(f"<section id='{key}' data-tab><h2>{esc(name)}</h2>{sections.get(key, '')}</section>")
            continue
        subnav = "".join(f"<a href='#{key}/{sub}'>{esc(subname)}</a>" for sub, subname in subs)
        panes = "".join(f"<div id='{key}-{sub}' data-sub><h3 class='subhead'>{esc(subname)}</h3>{sections.get(f'{key}/{sub}', '')}</div>"
                        for sub, subname in subs)
        body.append(f"<section id='{key}' data-tab><h2>{esc(name)}</h2><nav class='tabs sub' aria-label='{esc(name)}の中のタブ'>{subnav}</nav>{panes}</section>")
    return f"<nav class='tabs main' aria-label='タブ'>{nav}</nav>{''.join(body)}"


def tiles(items: list[tuple[str, str, str]]) -> str:
    """（名前, 値, 補足）の並び。補足は空でよい。"""
    return "<div class='tiles'>" + "".join(
        f"<div class='tile'><span class='label'>{esc(label)}</span><span class='value'>{value}</span>"
        + (f"<span class='sub'>{sub}</span>" if sub else "") + "</div>" for label, value, sub in items) + "</div>"


STYLE = """
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--fg:#0b0b0b;--muted:#52514e;--faint:#898781;--grid:#e1e0d9;--axis:#c3c2b7;
 --ring:rgba(11,11,11,.10);--wash:rgba(11,11,11,.07);--critical:#d03b3b;--warning:#b26a00;--good:#006300;
 --s1:#2a78d6;--s2:#eb6834;--s3:#1baf7a;--s4:#eda100;--s5:#e87ba4;--s6:#008300;--s7:#6250d6;--s8:#e34948;--s0:#898781;
 --h0:#efeee9;--h1:#cde2fb;--h2:#86b6ef;--h3:#3987e5;--h4:#256abf;--h5:#104281}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--fg:#f0efec;--muted:#c3c2b7;--faint:#898781;--grid:#2c2c2a;--axis:#383835;
 --ring:rgba(255,255,255,.10);--wash:rgba(255,255,255,.09);--critical:#e66767;--warning:#fab219;--good:#0ca30c;
 --s1:#3987e5;--s2:#d95926;--s3:#199e70;--s4:#c98500;--s5:#d55181;--s6:#0ca30c;--s7:#9085e9;--s8:#e66767;--s0:#898781;
 --h0:#242423;--h1:#104281;--h2:#1c5cab;--h3:#2a78d6;--h4:#5598e7;--h5:#9ec5f4}}
*{box-sizing:border-box}
body{background:var(--page);color:var(--fg);font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0}
main{max-width:980px;margin:0 auto;padding:12px 16px 40px}
header{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}
h1{font-size:1.3rem;margin:.2em 0}h2{font-size:1.15rem;margin:1.2em 0 .4em}h3{font-size:1rem;margin:0}
.note,small{color:var(--muted)}.note{margin:.2em 0;font-size:.9rem}
.tabs{display:flex;gap:4px;overflow-x:auto;background:var(--page);border-bottom:1px solid var(--grid);padding:6px 0;margin:4px 0 8px}
.tabs a{flex:0 0 auto;padding:6px 14px;border-radius:999px;color:var(--muted);text-decoration:none;white-space:nowrap}
.tabs a[aria-current=page]{background:var(--fg);color:var(--page)}
.tabs.main{position:sticky;top:0;z-index:2}
.tabs.sub{border-bottom:1px solid var(--grid);padding:0;margin:0 0 12px;gap:2px}.tabs.sub a{border-radius:0;padding:6px 12px;border-bottom:2px solid transparent}
.tabs.sub a[aria-current=page]{background:none;color:var(--fg);border-bottom-color:var(--fg);font-weight:600}
section>h2,.subhead{display:none}.nojs section>h2,.nojs .subhead{display:block}.nojs .tabs.sub{display:none}.subhead{margin:1em 0 .4em}
.card,figure.chart,article{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:12px 14px;margin:0 0 12px}
figure.chart{margin:0 0 12px}.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,430px),1fr));gap:0 12px}figcaption{margin-bottom:6px}
figure.chart svg{display:block;width:100%;max-width:560px;height:auto;overflow:visible}
.readout{margin:4px 0 0;font-size:.9rem;color:var(--muted);min-height:1.6em;font-variant-numeric:tabular-nums}
.tick{fill:var(--faint);font-variant-numeric:tabular-nums}
.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--axis);stroke-width:1}
.hit{fill:transparent;cursor:pointer;outline:none}.hit.on,.hit:focus{fill:var(--wash)}
.line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.dot{stroke:var(--surface);stroke-width:2}
.cell.on{stroke:var(--fg);stroke-width:1.5}
.c0,.k0{fill:var(--s0);background:var(--s0)}.l0{stroke:var(--s0)}
.c1,.k1{fill:var(--s1);background:var(--s1)}.l1{stroke:var(--s1)}.c2,.k2{fill:var(--s2);background:var(--s2)}.l2{stroke:var(--s2)}
.c3,.k3{fill:var(--s3);background:var(--s3)}.l3{stroke:var(--s3)}.c4,.k4{fill:var(--s4);background:var(--s4)}.l4{stroke:var(--s4)}
.c5,.k5{fill:var(--s5);background:var(--s5)}.l5{stroke:var(--s5)}.c6,.k6{fill:var(--s6);background:var(--s6)}.l6{stroke:var(--s6)}
.c7,.k7{fill:var(--s7);background:var(--s7)}.l7{stroke:var(--s7)}.c8,.k8{fill:var(--s8);background:var(--s8)}.l8{stroke:var(--s8)}
.h0{fill:var(--h0);background:var(--h0)}.h1{fill:var(--h1);background:var(--h1)}.h2{fill:var(--h2);background:var(--h2)}
.h3{fill:var(--h3);background:var(--h3)}.h4{fill:var(--h4);background:var(--h4)}.h5{fill:var(--h5);background:var(--h5)}
.track{fill:var(--grid)}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;list-style:none;margin:0 0 6px;padding:0;font-size:.85rem;color:var(--muted)}
.legend li{display:flex;align-items:center;gap:6px}
.key{display:inline-block;flex:0 0 auto}.key.box{width:10px;height:10px;border-radius:2px}.key.line{width:14px;height:2px;border-radius:1px}
.hbars{list-style:none;margin:0;padding:0}.hbars li{display:grid;grid-template-columns:minmax(5em,35%) minmax(48px,1fr) auto;gap:8px;align-items:center;margin:6px 0}
.hbars svg{width:100%;height:8px}.who{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.num{white-space:nowrap;font-variant-numeric:tabular-nums;font-size:.9rem}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin:0 0 12px}
.tile{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:10px 12px;display:flex;flex-direction:column;min-width:0}
.tile .label{font-size:.85rem;color:var(--muted)}.tile .value{font-size:1.35rem;font-weight:600;line-height:1.3;overflow-wrap:anywhere}
.tile .sub{font-size:.8rem;color:var(--muted)}
.status{list-style:none;padding:0;margin:0 0 12px}.status li{padding:8px 12px;border-radius:10px;margin:0 0 6px;border:1px solid var(--ring);background:var(--surface)}
.status .bad{color:var(--critical);font-weight:600}.status .warn,.warn{color:var(--warning)}.ok{color:var(--good)}
.people{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:10px}
article{margin:0;display:flex;flex-direction:column;gap:6px}
article h3{display:flex;flex-wrap:wrap;align-items:baseline;gap:0 8px}article h3 small{font-weight:400;font-size:.8rem}
dl.facts{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin:0;font-size:.92rem}
dl.facts dt{color:var(--muted);white-space:nowrap}dl.facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
.nowrap{white-space:nowrap}
.stopped{color:var(--critical);margin:0}
.toolbar{display:flex;align-items:center;gap:8px;margin:0 0 10px;flex-wrap:wrap}
.pick-bar button{padding:6px 14px;border-radius:999px}.pick-bar button[aria-pressed=true]{background:var(--fg);color:var(--page);border-color:var(--fg)}
.nojs .pick-bar{display:none}.view{display:contents}.view[hidden]{display:none}
select{font:inherit;padding:6px 8px;border-radius:8px;border:1px solid var(--axis);background:var(--surface);color:var(--fg)}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;font-size:.88rem;font-variant-numeric:tabular-nums}
caption{text-align:left;color:var(--muted);font-size:.85rem}
td,th{padding:5px 8px;border-bottom:1px solid var(--grid);text-align:left;white-space:nowrap}th{color:var(--muted);font-weight:600}
th button.sort{all:unset;cursor:pointer;color:var(--muted)}th button.sort:focus-visible{outline:2px solid var(--s1)}
th[aria-sort=descending] button.sort::after{content:" ▼"}th[aria-sort=ascending] button.sort::after{content:" ▲"}
details{margin-top:6px}summary{cursor:pointer;color:var(--muted);font-size:.9rem}
ul.plain{margin:0;padding-left:1.2em}
button,.button{display:inline-block;font:inherit;padding:8px 14px;border-radius:8px;border:1px solid var(--axis);background:var(--surface);color:var(--fg);text-decoration:none;cursor:pointer;text-align:center}
.danger{background:var(--critical);color:#fff;border-color:var(--critical)}
article .button{align-self:flex-start;margin-top:auto}
input{font:inherit;width:100%;padding:8px;margin:6px 0;border:1px solid var(--axis);border-radius:8px;background:var(--surface);color:var(--fg)}
"""

DASHBOARD_JS = """
document.documentElement.classList.remove('nojs');
const panes=[...document.querySelectorAll('[data-tab]')];
function mark(links,href){links.forEach(a=>a.setAttribute('aria-current',a.getAttribute('href')===href?'page':'false'))}
function show(scroll){const [top,sub]=location.hash.slice(1).split('/');const pane=panes.find(p=>p.id===top)||panes[0];
 panes.forEach(p=>{p.hidden=p!==pane});mark(document.querySelectorAll('.tabs.main a'),'#'+pane.id);
 const subs=[...pane.querySelectorAll('[data-sub]')];
 if(subs.length){const s=subs.find(x=>x.id===pane.id+'-'+sub)||subs[0];subs.forEach(x=>{x.hidden=x!==s});
  mark(pane.querySelectorAll('.tabs.sub a'),'#'+pane.id+'/'+s.id.slice(pane.id.length+1));}
 if(scroll)window.scrollTo(0,0);}
addEventListener('hashchange',()=>show(true));show(false);
document.querySelectorAll('figure.chart').forEach(f=>{const out=f.querySelector('.readout');
 const pick=e=>{const m=e.target.closest&&e.target.closest('[data-tip]');if(!m||!f.contains(m))return;
  f.querySelectorAll('.on').forEach(x=>x.classList.remove('on'));m.classList.add('on');out.textContent=m.getAttribute('data-tip');};
 ['pointerover','focusin','click'].forEach(t=>f.addEventListener(t,pick));});
const num=v=>v!==''&&v!==null&&!isNaN(v)?Number(v):null;
document.querySelectorAll('th[data-sort]').forEach(th=>{const b=document.createElement('button');b.type='button';b.className='sort';
 b.textContent=th.textContent;th.textContent='';th.appendChild(b);
 b.addEventListener('click',()=>{const t=th.closest('table'),body=t.tBodies[0],i=[...th.parentNode.children].indexOf(th);
  const dir=th.getAttribute('aria-sort')==='descending'?1:-1;t.querySelectorAll('th').forEach(x=>x.removeAttribute('aria-sort'));
  th.setAttribute('aria-sort',dir===1?'ascending':'descending');
  const key=r=>{const c=r.children[i];return c?c.getAttribute('data-v'):''};
  [...body.rows].sort((a,b)=>{const x=key(a),y=key(b),nx=num(x),ny=num(y);
   const c=nx!==null&&ny!==null?nx-ny:String(x).localeCompare(String(y),'ja');return c*dir;}).forEach(r=>body.appendChild(r));});});
const picks=[...document.querySelectorAll('[data-pick]')];
function pickView(v){document.querySelectorAll('[data-view]').forEach(e=>{e.hidden=e.dataset.view!==v});
 picks.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.pick===v)));try{localStorage.setItem('neplector-view',v)}catch(e){}}
if(picks.length){let v='person';try{v=localStorage.getItem('neplector-view')||v}catch(e){}
 if(!picks.some(b=>b.dataset.pick===v))v='person';picks.forEach(b=>b.addEventListener('click',()=>pickView(b.dataset.pick)));pickView(v);}
const order=document.getElementById('person-sort');
if(order){const box=document.querySelector('.people');const run=()=>{const k=order.value;
 [...box.children].sort((a,b)=>{const x=a.dataset[k]||'',y=b.dataset[k]||'',nx=num(x),ny=num(y);
  return k==='name'?x.localeCompare(y,'ja'):(nx!==null&&ny!==null?ny-nx:y.localeCompare(x));}).forEach(c=>box.appendChild(c));};
 order.addEventListener('change',run);run();}
"""
