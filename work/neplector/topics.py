"""話題の帳簿の整理：似た話題の名前を、1つの広い名前にまとめる（ADR 0008）。

AI に渡すのは、話題の名前と件数だけ（会話の本文は渡さない）。
まとめた結果（別名 → まとめた名前）は data/topic_aliases.json に保存し、人が手で直してもよい。
"""

from __future__ import annotations

import json
from typing import Callable

import re


# 「日常」「普段」の付く名前は、まとめた後の名前でも、ぜんぶ1つにまとめる（AI の名前の整理では、毎回少しずつ違う名前が出て、
# 同じような話題がいくつもできるため。Neptalyst の ADR 0047）。「非日常」と、アニメなどのジャンルの「日常系」は除く
EVERYDAY_TOPIC = "日常の雑談"
_EVERYDAY = re.compile(r"(?<!非)日常(?!系)|普段")


def canonical(name: str, aliases: dict[str, str]) -> str:
    """まとめた名前を返す（まとめ先がさらにまとめられていても、たどる。循環していれば、そこで止める）。
    たどった先に「日常」「普段」が付いていれば EVERYDAY_TOPIC にする（EVERYDAY_TOPIC は、ほかの名前にまとめない）。"""
    seen = {name}
    while name != EVERYDAY_TOPIC and name in aliases and aliases[name] not in seen:
        name = aliases[name]
        seen.add(name)
    return EVERYDAY_TOPIC if _EVERYDAY.search(name) else name


_COUNT_SUFFIX = re.compile(r"（\d+件）")


def build_consolidation_prompt(counts: dict[str, int]) -> str:
    listing = "\n".join(f"- {name}（{count}件）" for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    return (
        "コミュニティの会話に出てきた「話題」の名前の一覧です。同じものを指している名前（言い方が違うだけの名前）を、1つの名前にまとめてください。\n"
        "ルール：\n"
        "- まとめるのは、同じものを指す名前だけ。例：「食事と料理作り」と「料理」、「バイト生活」と「アルバイト」、「ネットワーク構築」と「ネットワーク」\n"
        "- 上の分類でくくらない。例：「ボーリング」「映画」「アニメ」を「娯楽」にしない。「旅行」を「日常生活」にしない。「ハッカソン」「ゲーム開発」を「開発」にしない。"
        "「マイクラ」「パズドラ」を「ゲーム」にしない。別々の行事の企画（「〇〇祭の出展企画」「〇〇会の企画」）を「企画」にしない\n"
        "- それぞれの話題は、別々の話題として扱われる。個性のある話題は、そのまま残す\n"
        "- まとめた名前（name）は、members の中の名前から1つ選ぶ（いちばん短く分かりやすいもの）。新しい名前を作らない\n"
        "- 迷ったら、まとめない。まとめない名前は、出力しない（2つ以上の名前を1つにまとめるときだけ書く）\n"
        "出力は、次の形の JSON だけです（説明文は付けない）：\n"
        '{"groups": [{"name": "料理", "members": ["食事と料理作り", "料理"]}]}\n'
        "\n"
        f"{listing}\n"
    )


def parse_consolidation(response: str, names: set[str]) -> dict[str, str]:
    """AI の返答から、別名 → まとめた名前 を作る。一覧に無い名前や、形のおかしい部分は捨てる。
    AI が一覧の「（12件）」まで名前に写すことがあるので、取り除いてから読む。
    返答が途中で打ち切られて JSON として読めないときは、最後まで書けているまとめだけを拾う。
    まとめた名前が一覧の名前でも members でもないまとめは捨てる（「企画」「ゲーム」のような大きなくくりを作らせない。ADR 0032）。"""
    text = _COUNT_SUFFIX.sub("", response).strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
        groups = data.get("groups", []) if isinstance(data, dict) else []
    except ValueError:
        groups = _complete_groups(text)
    aliases: dict[str, str] = {}
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, dict) or not isinstance(group.get("name"), str):
            continue
        target = group["name"].strip()
        members = group.get("members") if isinstance(group.get("members"), list) else []
        if target not in names or target not in members:
            continue
        for member in members:
            if isinstance(member, str) and member in names and member != target:
                aliases[member] = target
    return aliases


def _complete_groups(text: str) -> list:
    """打ち切られた返答から、{"name": ..., "members": [...]} の形で最後まで書けているものを拾う。"""
    decoder = json.JSONDecoder()
    groups = []
    for match in re.finditer(r'\{\s*"name"', text):
        try:
            group, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        groups.append(group)
    return groups


def consolidate(counts: dict[str, int], llm: Callable[[str], str], aliases: dict[str, str]) -> dict[str, str]:
    """今の帳簿（まとめた後の名前と件数）を AI にまとめ直させ、新しい別名の表を返す（元の表は変えない）。"""
    if len(counts) < 2:
        return dict(aliases)
    found = parse_consolidation(llm(build_consolidation_prompt(counts)), set(counts))
    merged = dict(aliases)
    merged.update(found)
    # 以前まとめ先だった名前がさらにまとめられたら、その別名もたどって新しいまとめ先にする
    return {alias: canonical(target, merged) for alias, target in merged.items() if canonical(target, merged) != alias}


def unchecked_names(counts: dict[str, int], checked: set[str] | None) -> list[str]:
    """前回の整理のあとに帳簿に入った名前。前回の整理で見た名前どうしは、もうまとめるか決めてあるので、
    新しい名前が無ければ、整理する必要は無い（AI を呼ばない。ADR 0040）。一度も整理していなければ、全部を新しいとみなす。"""
    return sorted(n for n in counts if checked is None or n not in checked)

