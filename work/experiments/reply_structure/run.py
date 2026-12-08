"""実験：AI は「どの発言を受けて書かれたか」（返信ボタンなしの返信・自分への返信・連投）を読み取れるか。

架空の会話（cases.py）を、本番と同じ形の会話の記録（transcript.py）にして AI に渡し、正解と比べる。
本番のコードは変えない。結果は同じフォルダの results-<日時>.md に書く。

使い方（work フォルダで）：
    ..\\.venv\\Scripts\\python.exe -X utf8 experiments/reply_structure/run.py [--trials 3] [--models claude-haiku-5-5,claude-sonnet-5-5]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))   # work
sys.path.insert(0, str(HERE))

from cases import CASES  # noqa: E402
from neplector.env import load_env  # noqa: E402
from neplector.llm import Usage, make_claude_llm  # noqa: E402
from neplector.models import Message, Thread  # noqa: E402
from neplector.transcript import render_transcripts  # noqa: E402

JST = timezone(timedelta(hours=9))
DAY = datetime(2026, 11, 5, tzinfo=JST)
PSEUDONYMS = {f"u{x}": f"メンバー{x}" for x in "ABCDE"}


def build_thread(case: dict) -> Thread:
    messages = []
    for i, (author, hhmm, text, reply_to, _truth, _category) in enumerate(case["messages"], start=1):
        hour, minute = map(int, hhmm.split(":"))
        messages.append(Message(
            id=f"id{i}", author_id=f"u{author}", author_is_bot=False, type=19 if reply_to else 0, content=text,
            created_at=DAY.replace(hour=hour, minute=minute, second=i), reply_to_id=f"id{reply_to[1:]}" if reply_to else None,
            reactions=(), has_attachments=False))
    return Thread(id="t1", parent_id="c1", title=case["title"], tags=(), created_at=DAY, messages=tuple(messages))


# 指示の版。original は親を複数可（最初の版）。multi は親を複数可、single は親を1つ。
# time は「1時間以上前の発言を受けることは少ない」の手がかり、gap は間が空いたところに「（1時間19分あいて）」の行を入れる
VARIANTS = ("original", "single", "single_time", "multi_time", "single_time_gap", "multi_time_gap", "single_othertime_gap")
GAP_LINE = timedelta(minutes=30)   # これ以上あいたところに、あいた時間の行を入れる


def build_prompt(transcript_text: str, first_message: str | None = None, variant: str = "original") -> str:
    multi = variant == "original" or variant.startswith("multi")
    to_rule = ("- reply：受けた発言を1つ以上。いくつかの発言にまとめて反応したなら全部\n" if multi else
               "- reply：受けた発言を1つだけ。いくつかの発言に反応しているように見えても、いちばん直接に受けている1つを選ぶ\n")
    time_rule = ("- 返信ボタンを使わずに、時間が大きく空いた（目安として1時間以上前の）発言を受けることは少ないです。"
                 "間が空いたあとの発言は、その発言にはっきり触れていない限り new にしてください\n" if "_time" in variant else "")
    if "othertime" in variant:
        time_rule = ("- 返信ボタンを使わずに、ほかの人の、時間が大きく空いた（目安として1時間以上前の）発言を受けることは少ないです。"
                     "間が空いたあとの発言は、その発言にはっきり触れていない限り new にしてください。"
                     "ただし、自分の前の投稿への補足・その後の報告は、時間が空いていてもその投稿への reply です\n")
    if "gap" in variant:
        time_rule += "- 「（1時間19分あいて）」のような行は、前の発言から、それだけ時間が空いたしるしです\n"
    first_rule = (f"- 判定するのは、{first_message} から後の発言だけです。それより前の発言は、流れを知るための参考です（受けた発言としては選んでよい）\n"
                  if first_message else "")
    return (
        "あなたは、コミュニティの会話を読み、発言ごとに「どの発言を受けて書かれたか」を判定する係です。\n"
        "このチャットでは、返信ボタンを使わずに返事をすることが多く、1つの話を何回かに分けて書く（連投する）ことも多いです。\n"
        "\n"
        "発言ごとに、type を次のどれかに決めてください：\n"
        "- new：前の発言を受けずに、新しく話し始めた（つぶやき・話題の切り替え・あいさつなど）\n"
        "- continuation：同じ人の、直前の自分の発言の続き。1つの話を分けて書いた、または言い足した\n"
        "- reply：前の発言（ほかの人の発言でも、自分の発言でもよい）を受けて、答えた・反応した・触れた\n"
        "\n"
        "to には、受けた発言の番号を書きます：\n"
        + to_rule
        + "- continuation：続けた自分の発言を1つ\n"
        "- new：空の配列\n"
        "\n"
        "手がかり：\n"
        "- 行の ↩m3 は、返信ボタンで m3 に返信したしるしです\n"
        "- 時刻も手がかりにしてください。同じ人が続けてすぐ書いたものは continuation のことが多く、時間が空いて別の話なら new です\n"
        "- 自分の前の投稿に、時間がたってから触れたもの（補足・その後の報告）は、その投稿への reply です\n"
        + time_rule
        + "- 迷ったら、いちばん直接に受けている発言を選んでください\n"
        + first_rule
        + "\n"
        "判定する発言すべてについて、1回ずつ書いてください。出力は、次の形の JSON だけです。説明文やコードブロックは付けないでください。\n"
        '{"messages": [{"message": "m1", "type": "new", "to": []}, {"message": "m2", "type": "reply", "to": ["m1"]}]}\n'
        "\n"
        "以下が会話の記録です。\n"
        + transcript_text
    )


def parse(text: str) -> dict[str, tuple[str, frozenset[str]]]:
    start, end = text.find("{"), text.rfind("}")
    data = json.loads(text[start:end + 1])
    result = {}
    for item in data.get("messages", []):
        to = item.get("to") or []
        result[str(item.get("message"))] = (str(item.get("type")), frozenset(str(t) for t in to))
    return validate(result)


def _number(local: str) -> int:
    return int(local[1:]) if local[:1] == "m" and local[1:].isdigit() else 10**9


def validate(answers: dict[str, tuple[str, frozenset[str]]]) -> dict[str, tuple[str, frozenset[str]]]:
    """機械の確かめ（発案者の案）：親は自分より前の発言だけ。2つ以上なら、いちばん後の発言を親にする。"""
    result = {}
    for local, (kind, to) in answers.items():
        earlier = [t for t in to if _number(t) < _number(local)]
        result[local] = (kind, frozenset({max(earlier, key=_number)}) if earlier else frozenset())
    return result


def add_gap_lines(text: str, times: dict[str, datetime]) -> str:
    """間が GAP_LINE 以上あいた発言の前に「（1時間19分あいて）」の行を入れる。times は発言の番号 → 書いた時刻。"""
    out, previous = [], None
    for line in text.split("\n"):
        local = line.split(" ", 1)[0]
        if local in times:
            if previous is not None and times[local] - previous >= GAP_LINE:
                minutes = int((times[local] - previous).total_seconds() // 60)
                hours, rest = divmod(minutes, 60)
                out.append(f"（{hours}時間{rest}分あいて）" if hours else f"（{rest}分あいて）")
            previous = times[local]
        out.append(line)
    return "\n".join(out)


def matches(pred: tuple[str, frozenset[str]] | None, truth: list) -> tuple[bool, bool]:
    """(種類が合う, 種類と先の両方が合う)"""
    if pred is None:
        return False, False
    kind, to = pred
    kind_ok = any(kind == k for k, _, _ in truth)
    for k, mode, targets in truth:
        if kind != k:
            continue
        if mode == "exact" and to == targets:
            return True, True
        if mode == "within" and to and to <= targets:
            return True, True
    return kind_ok, False


def fmt(pred) -> str:
    if pred is None:
        return "（答え無し）"
    kind, to = pred
    return f"{kind} {','.join(sorted(to, key=lambda m: int(m[1:]))) or '-'}"


def fmt_truth(truth) -> str:
    parts = []
    for kind, mode, targets in truth:
        t = ",".join(sorted(targets, key=lambda m: int(m[1:]))) or "-"
        parts.append(f"{kind} {t}" + ("（のどれか）" if mode == "within" and len(targets) > 1 else ""))
    return " / ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--models", default="claude-haiku-5-5,claude-sonnet-5-5")
    parser.add_argument("--variant", default="original", choices=VARIANTS)
    parser.add_argument("--effort", default="medium", choices=("low", "medium", "high"))
    args = parser.parse_args()
    load_env(HERE.parent.parent.parent / ".env")
    models = args.models.split(",")
    usages = {m: Usage() for m in models}
    llms = {m: make_claude_llm(model=m, usage=usages[m], effort=args.effort) for m in models}

    prompts = []
    for case in CASES:
        thread = build_thread(case)
        transcripts = render_transcripts(thread, PSEUDONYMS)
        assert len(transcripts) == 1
        text = transcripts[0].text
        if "gap" in args.variant:
            created = {m.id: m.created_at for m in thread.messages}
            text = add_gap_lines(text, {local: created[mid] for local, mid in transcripts[0].local_to_message.items()})
        prompts.append(build_prompt(text, variant=args.variant))

    jobs = [(m, ci, t) for m in models for ci in range(len(CASES)) for t in range(args.trials)]

    def run(job):
        model, ci, _trial = job
        try:
            return job, parse(llms[model](prompts[ci])), None
        except Exception as e:   # 読めない返事も結果として数える
            return job, {}, f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run, jobs))

    lines = [f"# 応答先の読み取りの実験（{datetime.now(JST):%Y-%m-%d %H:%M}）", "",
             f"架空の会話 {len(CASES)} 本・発言 {sum(len(c['messages']) for c in CASES)} 件、各 {args.trials} 回。指示の版：{args.variant}。考える量は {args.effort}。", ""]
    errors_by_model = defaultdict(list)
    for model in models:
        per_cat = defaultdict(lambda: [0, 0, 0])   # 件数, 種類が合う, 全部合う
        total = [0, 0, 0]
        stable = [0, 0]
        wrong = Counter()
        for ci, case in enumerate(CASES):
            preds_by_trial = [r[1] for r in results if r[0][0] == model and r[0][1] == ci]
            for (job, _p, err) in results:
                if job[0] == model and job[1] == ci and err:
                    errors_by_model[model].append(f"{case['name']}：{err}")
            for i, (_a, _h, _t, _r, truth, category) in enumerate(case["messages"], start=1):
                local = f"m{i}"
                answers = []
                for preds in preds_by_trial:
                    pred = preds.get(local)
                    kind_ok, all_ok = matches(pred, truth)
                    for bucket in (per_cat[category], total):
                        bucket[0] += 1
                        bucket[1] += kind_ok
                        bucket[2] += all_ok
                    answers.append(fmt(pred))
                    if not all_ok:
                        wrong[(case["name"], local, case["messages"][i - 1][0], case["messages"][i - 1][2], fmt(pred), fmt_truth(truth))] += 1
                stable[0] += 1
                stable[1] += len(set(answers)) == 1
        cost = usages[model].cost_usd(model)
        lines += [f"## {model}", "",
                  f"- 種類が合った：{total[1]}/{total[0]}（{total[1] / total[0]:.0%}）",
                  f"- 種類と先の両方が合った：{total[2]}/{total[0]}（{total[2] / total[0]:.0%}）",
                  f"- {args.trials} 回とも同じ答えだった発言：{stable[1]}/{stable[0]}",
                  f"- 呼び出し {usages[model].calls} 回・入力 {usages[model].input_tokens} トークン・出力 {usages[model].output_tokens} トークン・"
                  f"費用 {'不明' if cost is None else f'${cost:.3f}'}", "",
                  "| 分類 | 件数 | 種類が合う | 両方が合う |", "|---|---|---|---|"]
        for category, (n, k, a) in sorted(per_cat.items()):
            lines.append(f"| {category} | {n} | {k / n:.0%} | {a / n:.0%} |")
        lines += ["", "### 外れた発言", "", "| 会話 | 発言 | 人 | 本文 | AI の答え | 正解 | 回数 |", "|---|---|---|---|---|---|---|"]
        for (name, local, author, text, got, want), count in sorted(wrong.items(), key=lambda x: (x[0][0], int(x[0][1][1:]))):
            lines.append(f"| {name} | {local} | {author} | {text} | {got} | {want} | {count} |")
        if errors_by_model[model]:
            lines += ["", "### 読めなかった返事", ""] + [f"- {e}" for e in errors_by_model[model]]
        lines.append("")

    lines += ["## 会話の記録（AI に渡した形）", ""]
    for case, prompt in zip(CASES, prompts):
        lines += [f"### {case['name']}", "", "```", prompt.split("以下が会話の記録です。\n", 1)[1], "```", ""]
    out = HERE / f"results-{datetime.now(JST):%Y%m%d-%H%M}-{args.variant}-{args.effort}.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"書きました：{out}")
    for model in models:
        print(model, usages[model])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
