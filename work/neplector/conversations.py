"""会話が落ち着いたら読む（ADR 0015 判断2）：まだ読んでいない発言を会話のまとまりに分け、読んでよいものを選ぶ。"""

from __future__ import annotations

from datetime import datetime, timedelta

from neplector.models import Message


def pick_conversations(
    messages: list[Message],
    now: datetime,
    gap: timedelta = timedelta(hours=2),
    span: timedelta = timedelta(hours=24),
    max_messages: int = 100,
) -> list[tuple[Message, ...]]:
    ordered = sorted(messages, key=lambda message: message.created_at)
    if not ordered:
        return []

    groups: list[list[Message]] = []
    current: list[Message] = []
    for message in ordered:
        if current:
            if (
                message.created_at - current[-1].created_at >= gap
                or message.created_at - current[0].created_at >= span
                or len(current) >= max_messages
            ):
                groups.append(current)
                current = []
        current.append(message)
    groups.append(current)

    picked: list[tuple[Message, ...]] = []
    for index, group in enumerate(groups):
        if index < len(groups) - 1:
            picked.append(tuple(group))
            continue
        if (
            now - group[-1].created_at >= gap
            or now - group[0].created_at >= span
            or len(group) >= max_messages
        ):
            picked.append(tuple(group))
    return picked
