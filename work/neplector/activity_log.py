"""Neplector の動き（定期実行・bot）を、設定した Discord のチャンネルに1行ずつ書く（Neptalyst の ADR 0018）。

`-#`（小さい文字）で書き、誰もメンションしない（通知音も鳴らさない）。成功か失敗かを、Discord を開いてすぐ見るための記録。
本人が除外した・戻った、という動きは書かない（誰が外れたかは、ほかの人に分からないようにする。ADR 0016）。
送れなくても、本来の処理は止めない。
"""

from __future__ import annotations

import re

MAX_CHARS = 300
_MENTION = re.compile(r"<(?:@[!&]?|#)\d+>|@(?=everyone|here)")


def format_line(icon: str, text: str) -> str:
    """`-# ✅ 本文` の1行。改行はつぶし、メンションの形（<@123>・@everyone など）は無害にし、長いときは切る。"""
    body = " ".join(_MENTION.sub("…", text).split())
    if len(body) > MAX_CHARS:
        body = body[: MAX_CHARS - 1] + "…"
    return f"-# {icon} {body}"


def post_log(client, channel_id: str, icon: str, text: str) -> bool:
    """1行を投稿する（サイレント・メンションなし）。送れなかったら False（例外は出さない）。"""
    try:
        client.post_message(channel_id, format_line(icon, text), silent=True)
        return True
    except Exception:  # noqa: BLE001（記録が送れなくても、本来の処理は止めない）
        return False


