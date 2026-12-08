"""実際の会話の実験の採点：発案者が確かめた表（前の答え＋直し）を正解にして、新しい答えと比べる。

正解 = 前の答え。ただし corrections にある発言は、その答えに置き換える。
本文は表示しない（番号と答えだけ）。

使い方（work フォルダで）：
    python experiments/reply_structure/grade.py <前の json> <新しい json> <直しの json>
直しの json：[{"conversation": 2, "message": "m36", "type": "new", "to": []}, ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def load(path: str) -> dict[tuple[int, str], tuple[str, tuple[str, ...]]]:
    return {(x["conversation"], x["message"]): (x["type"], tuple(sorted(x["to"]))) for x in json.loads(Path(path).read_text(encoding="utf-8"))}


def main() -> int:
    old, new, corrections = load(sys.argv[1]), load(sys.argv[2]), load(sys.argv[3])
    if set(old) != set(new):
        print("前と同じ会話・同じ発言になっていません。比べられません")
        print("前だけにある：", sorted(set(old) - set(new))[:10])
        print("新しいほうだけにある：", sorted(set(new) - set(old))[:10])
        return 1
    truth = {**old, **corrections}
    right_old = sum(old[k] == truth[k] for k in truth)
    right_new = sum(new[k] == truth[k] for k in truth)
    print(f"前の指示：{right_old}/{len(truth)}　新しい指示：{right_new}/{len(truth)}")
    for key in sorted(truth):
        if new[key] != truth[key] or old[key] != truth[key]:
            mark = "○" if new[key] == truth[key] else "×"
            print(f"  会話{key[0]} {key[1]}：正解 {truth[key]}　前 {old[key]}　新 {new[key]}　{mark}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
