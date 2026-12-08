OPTED_OUT_AUTHOR = "__opted_out__"

import re
from dataclasses import replace
from typing import Sequence

from neplector.models import Thread, Message, Reaction


def filter_thread(thread: Thread, opted_out: frozenset[str]) -> Thread:
    new_messages: list[Message] = []
    for msg in thread.messages:
        if msg.author_is_bot:
            continue
        if msg.type not in (0, 19):
            continue
        if not msg.content.strip():
            continue

        if msg.author_id in opted_out:
            new_msg = replace(
                msg,
                author_id=OPTED_OUT_AUTHOR,
                author_name="",
                content="[除外]",
                reactions=(),
            )
        else:
            new_reactions: list[Reaction] = []
            for r in msg.reactions:
                new_ids = tuple(uid for uid in r.user_ids if uid not in opted_out)
                if new_ids:
                    new_reactions.append(replace(r, user_ids=new_ids, count=len(new_ids)))
                else:
                    new_reactions.append(replace(r, user_ids=new_ids))
            new_msg = replace(msg, reactions=tuple(new_reactions))

        new_messages.append(new_msg)

    return replace(thread, messages=tuple(new_messages))


def _pseudo_name(index: int) -> str:
    # 0 -> A, 1 -> B, ..., 25 -> Z, 26 -> AA, 27 -> AB
    s = ""
    n = index
    while True:
        s = chr(ord('A') + (n % 26)) + s
        n = n // 26 - 1
        if n < 0:
            break
    return "メンバー" + s


def assign_pseudonyms(user_ids: Sequence[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    seen: set[str] = set()
    counter = 0
    for uid in user_ids:
        if uid == OPTED_OUT_AUTHOR:
            continue
        if uid in seen:
            continue
        seen.add(uid)
        result[uid] = _pseudo_name(counter)
        counter += 1
    return result


# <@123> or <@!123>
_MENTION_RE = re.compile(r"<@!?(\d+)>")
# <:name:123> or <a:name:123>
_CUSTOM_EMOJI_RE = re.compile(r"<a?:(\w+):\d+>")
# http:// or https:// URL
_URL_RE = re.compile(r"https?://[^\s]+")


def clean_content(content: str, pseudonyms: dict[str, str]) -> str:
    def replace_mention(m: re.Match) -> str:
        uid = m.group(1)
        if uid in pseudonyms:
            return "@" + pseudonyms[uid]
        return "@(不明)"

    def replace_emoji(m: re.Match) -> str:
        return ":" + m.group(1) + ":"

    result = _MENTION_RE.sub(replace_mention, content)
    result = _CUSTOM_EMOJI_RE.sub(replace_emoji, result)
    result = _URL_RE.sub("<URL>", result)
    return result.strip()


