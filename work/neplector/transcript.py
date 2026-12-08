from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta, timezone

from .models import Message, Thread
from .preprocess import OPTED_OUT_AUTHOR, clean_content

JST = timezone(timedelta(hours=9))


def _pseudo_name(pseudonyms: dict[str, str], author_id: str) -> str:
    if author_id == OPTED_OUT_AUTHOR:
        return "[除外]"
    return pseudonyms.get(author_id, "@(不明)")


def _format_reactions(message: Message) -> str:
    if not message.reactions:
        return ""
    parts = [f"{r.emoji}{r.count}" for r in message.reactions]
    return "[" + " ".join(parts) + "]"


def _format_content(content: str) -> str:
    content = content.replace("\n", "⏎")
    if len(content) > 500:
        content = content[:500] + "…"
    return content


def _format_message_line(
    local_id: str,
    message: Message,
    pseudonyms: dict[str, str],
    reply_ref: str,
) -> str:
    name = _pseudo_name(pseudonyms, message.author_id)
    time_str = message.created_at.astimezone(JST).strftime("%H:%M")
    content = _format_content(clean_content(message.content, pseudonyms))
    reactions = _format_reactions(message)
    line = f"{local_id} {name} {time_str}"
    if reply_ref:
        line += f" {reply_ref}"
    if reactions:
        line += f" {reactions}"
    line += f": {content}"
    return line


@dataclass(frozen=True)
class Transcript:
    text: str
    pseudonym_to_user: dict[str, str] = field(default_factory=dict)
    local_to_message: dict[str, str] = field(default_factory=dict)
    local_to_author: dict[str, str] = field(default_factory=dict)


def render_transcripts(
    thread: Thread,
    pseudonyms: dict[str, str],
    max_chars: int = 6000,
) -> list[Transcript]:
    messages = thread.messages
    if not messages:
        return []

    tag_str = ", ".join(thread.tags) if thread.tags else "なし"
    header = f"【スレッド】タイトル：{thread.title}／タグ：{tag_str}"
    index_of = {msg.id: i for i, msg in enumerate(messages)}

    def render_at(i: int, start: int) -> list[str]:
        # メッセージ i の行（必要なら日付区切り行つき）。start は今の区切りの先頭の番号
        msg = messages[i]
        ref = ""
        if msg.reply_to_id is not None:
            target = index_of.get(msg.reply_to_id)
            if target is not None and start <= target < i:
                ref = f"↩m{target + 1}"
            else:
                ref = "↩(前)"
        lines: list[str] = []
        if i > 0:
            day = msg.created_at.astimezone(JST).date()
            prev_day = messages[i - 1].created_at.astimezone(JST).date()
            if day != prev_day:
                lines.append(f"--- {day.isoformat()} ---")
        lines.append(_format_message_line(f"m{i + 1}", msg, pseudonyms, ref))
        return lines

    segments: list[tuple[int, int, list[str]]] = []
    start = 0
    seg_lines: list[str] = [header]
    length = len(header)
    for i in range(len(messages)):
        lines = render_at(i, start)
        added = sum(len(line) + 1 for line in lines)
        if i > start and length + added > max_chars:
            segments.append((start, i, seg_lines))
            start = i
            seg_lines = [header]
            length = len(header)
            lines = render_at(i, start)
            added = sum(len(line) + 1 for line in lines)
        seg_lines.extend(lines)
        length += added
    segments.append((start, len(messages), seg_lines))

    transcripts: list[Transcript] = []
    for seg_start, seg_end, seg in segments:
        local_to_message: dict[str, str] = {}
        local_to_author: dict[str, str] = {}
        pseudonym_to_user: dict[str, str] = {}
        for i in range(seg_start, seg_end):
            msg = messages[i]
            local_id = f"m{i + 1}"
            local_to_message[local_id] = msg.id
            local_to_author[local_id] = msg.author_id
            if msg.author_id != OPTED_OUT_AUTHOR:
                pseudo = pseudonyms.get(msg.author_id)
                if pseudo is not None:
                    pseudonym_to_user[pseudo] = msg.author_id
        transcripts.append(
            Transcript(
                text="\n".join(seg),
                pseudonym_to_user=pseudonym_to_user,
                local_to_message=local_to_message,
                local_to_author=local_to_author,
            )
        )
    return transcripts
