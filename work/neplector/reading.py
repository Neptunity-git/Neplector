"""AI の読み取りの結果の型（ADR 0010・0016）。

会話のまとまりごとの読み取り（話題）は scene.Scene を使う。ここは発言ごとの印。
"""

from __future__ import annotations

from dataclasses import dataclass

# 印の語彙（ADR 0016。「何が起きたか」だけ。定義は labeling_prompt.DEFINITIONS）
LABELS = (
    "question", "answer", "request", "gratitude", "celebration", "welcome", "agree", "disagree",
    "proposal", "wish", "opinion", "humor", "share", "work", "progress", "learned", "personal_news",
    "self_intro", "announcement", "decision",
)

# 相手が要る印。member：会話に出てくる人（自分以外）、message：会話の中の発言（自分以外の発言）。
# _optional は、相手が分からなくても印は残す（相手の列が空になる）。ここに無い印は、相手を持たない
TARGETS = {
    "answer": "message_optional",
    "agree": "message",
    "disagree": "message",
    "request": "member_optional",
    "gratitude": "member",
    "celebration": "member",
    "welcome": "member",
}


@dataclass(frozen=True)
class Label:
    """1つの発言に付いた印。"""

    message_id: str
    label: str  # LABELS のどれか
    target_user_id: str | None = None  # TARGETS が member・member_optional の印：相手の人
    target_message_id: str | None = None  # TARGETS が message・message_optional の印：相手の発言
    reason: str = ""  # AI が書いた一文の理由。仮名は {user:ユーザーID} に置き換えたもの（ADR 0007）
