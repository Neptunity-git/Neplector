"""画像を読む（ADR 0063）。文字は文字用のモデル（PaddleOCR）が元の大きさで、種類と説明は説明用のモデル（4B）が読む。

AI 係は引数で受け取る（`llm.make_image_llm` で作る `(指示文, 画像) -> 文字列` の関数。テストでは偽物）。
指示文を変えたら PROMPT_VERSION を上げる（ADR 0002 判断3）。読んだ結果には、この版が残る。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable

PROMPT_VERSION = "1"
KINDS = ("photo", "screenshot", "illustration", "document", "other")
DESCRIPTION_MAX_CHARS = 500   # 説明がこれより長ければ切る（説明用のモデルが書きすぎたとき）

DESCRIBE_PROMPT = """この画像について、次の形の JSON だけを返してください。ほかの文は書かないでください。
{"kind": "photo | screenshot | illustration | document | other のどれか",
 "description": "何が写っているかを、日本語で1〜2文"}"""


class ImageReadingError(ValueError):
    """説明用のモデルの返事が2回とも読めなかったときに出す。"""
    pass


@dataclass(frozen=True)
class ImageReading:
    kind: str
    description: str
    text: str


def parse_description(reply: str) -> tuple[str, str]:
    """説明用のモデルの返事から (種類, 説明) を返す。"""
    start = reply.index("{")
    end = reply.rindex("}")
    data = json.loads(reply[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("辞書でない")
    description = data.get("description")
    if not isinstance(description, str):
        raise ValueError("説明が文字列でない")
    description = description.strip()
    if not description:
        raise ValueError("説明が空")
    description = description[:DESCRIPTION_MAX_CHARS]
    kind = data.get("kind")
    if isinstance(kind, str):
        kind = kind.strip().lower()
        if kind not in KINDS:
            kind = "other"
    else:
        kind = "other"
    return kind, description


def read_image(image: bytes, text_llm: Callable[[str, bytes], str], describe_llm: Callable[[str, bytes], str]) -> ImageReading:
    """画像を文字と説明の2つのモデルで読み、まとめる。"""
    text = text_llm("", image).strip()
    for _ in range(2):   # 返事が読めなければ、もう1回だけ聞く
        reply = describe_llm(DESCRIBE_PROMPT, image)   # AI 係の例外はつかまえない
        try:
            kind, description = parse_description(reply)
        except ValueError:
            continue
        return ImageReading(kind=kind, description=description, text=text)
    raise ImageReadingError("説明用のモデルの返事が2回とも読めませんでした")
