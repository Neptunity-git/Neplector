from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Collection, Mapping, Sequence

AI_CATEGORIES = ("answered_question", "made_proposal", "livened_up", "sharp_opinion", "celebrated", "thanked")



@dataclass(frozen=True)
class Reaction:
    emoji: str
    count: int                                # 普通とスーパーの合計
    user_ids: tuple[str, ...]                 # 普通のリアクションの人
    burst_count: int = 0                      # スーパーリアクションの数
    burst_user_ids: tuple[str, ...] = ()      # スーパーリアクションの人


@dataclass(frozen=True)
class Poll:
    question: str
    answers: tuple[tuple[int, str], ...]
    expires_at: datetime | None
    multiselect: bool
    votes: tuple[tuple[int, str], ...] = ()
    answer_emojis: tuple[tuple[int, str], ...] = ()   # (選択肢, 絵文字)。絵文字のある選択肢だけ


@dataclass(frozen=True)
class AttachmentFile:
    """添付ファイルの1つ。ファイル自体と名前は持たない（ADR 0036）。"""

    id: str
    kind: str
    content_type: str | None
    extension: str | None
    size: int | None
    url: str | None
    width: int | None = None
    height: int | None = None
    duration_secs: float | None = None
    spoiler: bool = False
    from_forward: bool = False     # 転送の中身の添付（ADR 0040）
    filename: str | None = None    # ファイル名。本文と同じ扱いで残す（ADR 0045）。日本語などは Discord が落とす
    title: str | None = None       # 元の名前（拡張子なし）。日本語などはここにだけ残る（ADR 0045）


@dataclass(frozen=True)
class Sticker:
    id: str
    name: str | None
    format_type: int | None


@dataclass(frozen=True)
class ForwardSource:
    message_id: str | None
    channel_id: str | None
    guild_id: str | None
    content: str = ""              # 転送の中身の文。Discord は元の発言者を渡さない（ADR 0040）
    created_at: datetime | None = None


@dataclass(frozen=True)
class Message:
    id: str
    author_id: str
    author_is_bot: bool
    type: int
    content: str
    created_at: datetime
    reply_to_id: str | None
    reactions: tuple[Reaction, ...]
    has_attachments: bool
    author_name: str = ""  # 表示名。AI には渡さない。ローカルのレポートだけで使う
    edited_at: datetime | None = None
    pinned: bool = False
    sticker: bool = False
    forwarded: bool = False
    attachment_kinds: tuple[str, ...] = ()
    mentions: tuple[tuple[str, str], ...] = ()
    links: tuple[str, ...] = ()
    poll: Poll | None = None
    attachment_files: tuple[AttachmentFile, ...] = ()
    flags: int = 0                 # Discord の印の番号（サイレント・ボイスメッセージ・リンクの展開を隠す、など）
    webhook_id: str | None = None
    stickers: tuple[Sticker, ...] = ()
    forward_source: ForwardSource | None = None


@dataclass(frozen=True)
class Thread:
    id: str
    parent_id: str
    title: str
    tags: tuple[str, ...]
    created_at: datetime
    messages: tuple[Message, ...]
    owner_id: str = ""  # スレッドを立てた人。テキストチャンネル本体（id がチャンネルの ID）は空
    archived: bool = False
    locked: bool = False


PRIVATE_THREAD = 12   # 招かれた人だけが見えるスレッド。読まない（ADR 0033・0039）


def is_private_thread(raw: dict) -> bool:
    return raw.get("type") == PRIVATE_THREAD


def emoji_key(emoji: dict) -> str:
    """絵文字の書き方。普通の絵文字はそのまま、カスタム絵文字は「名前:ID」。"""
    name = emoji.get("name") or ""
    emoji_id = emoji.get("id")
    return name if emoji_id is None else f"{name}:{emoji_id}"


def snowflake_to_datetime(snowflake_id: str) -> datetime:
    return datetime.fromtimestamp(((int(snowflake_id) >> 22) + 1420070400000) / 1000, tz=timezone.utc)


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_reactions(raw: dict) -> tuple[Reaction, ...]:
    reactions: list[Reaction] = []
    for item in raw.get("reactions") or []:
        reactions.append(
            Reaction(
                emoji=emoji_key(item.get("emoji") or {}),
                count=int(item.get("count", 0)),
                user_ids=(),
                burst_count=int((item.get("count_details") or {}).get("burst", 0)),
            )
        )
    return tuple(reactions)


def find_links(text: str) -> tuple[str, ...]:
    pattern = re.compile(r"https?://[^\s<>\(\)\[\]]+")
    seen: set[str] = set()
    links: list[str] = []
    for match in pattern.finditer(text):
        url = match.group(0)
        while url and url[-1] in ".,!?;:'\"":
            url = url[:-1]
        if url and url not in seen:
            seen.add(url)
            links.append(url)
    return tuple(links)


def _parse_poll(raw: dict) -> Poll:
    question = (raw.get("question") or {}).get("text") or ""
    answers: list[tuple[int, str]] = []
    answer_emojis: list[tuple[int, str]] = []
    for answer in raw.get("answers") or []:
        answer_id = int(answer.get("answer_id", 0))
        media = answer.get("poll_media") or {}
        text = media.get("text") or ""
        answers.append((answer_id, text))
        if media.get("emoji"):
            answer_emojis.append((answer_id, emoji_key(media["emoji"])))
    expiry = raw.get("expiry")
    expires_at = _parse_timestamp(expiry) if expiry else None
    multiselect = bool(raw.get("allow_multiselect", False))
    return Poll(
        question=question,
        answers=tuple(answers),
        expires_at=expires_at,
        multiselect=multiselect,
        answer_emojis=tuple(answer_emojis),
    )


def _attachment_kind(content_type: str | None) -> str:
    if not content_type:
        return "other"
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("video/"):
        return "video"
    if content_type.startswith("audio/"):
        return "audio"
    return "other"


def _extension(filename: object) -> str | None:
    """ファイル名は人の情報を含むことがあるので残さず、拡張子だけを取り出す。"""
    name = str(filename or "")
    suffix = name.rsplit(".", 1)[1].lower() if "." in name else ""
    return suffix if suffix.isalnum() and len(suffix) <= 10 else None


def _is_spoiler(item: dict) -> bool:
    return bool(int(item.get("flags") or 0) & 8) or str(item.get("filename") or "").startswith("SPOILER_")


def _attachment_file(item: dict, from_forward: bool = False) -> AttachmentFile:
    return AttachmentFile(
        id=str(item.get("id")),
        kind=_attachment_kind(item.get("content_type")),
        content_type=item.get("content_type"),
        extension=_extension(item.get("filename")),
        size=item.get("size"),
        url=item.get("url"),
        width=item.get("width"),
        height=item.get("height"),
        duration_secs=item.get("duration_secs"),
        spoiler=_is_spoiler(item),
        from_forward=from_forward,
        filename=str(item["filename"]) if item.get("filename") else None,
        title=str(item["title"]) if item.get("title") else None,
    )


def _snapshot(raw: dict) -> dict:
    """転送の中身。Discord の資料では配列だが、今は1つだけ。"""
    snapshots = raw.get("message_snapshots") or []
    return (snapshots[0].get("message") or {}) if snapshots else {}


def parse_message(raw: dict) -> Message:
    author = raw.get("author") or {}
    message_reference = raw.get("message_reference") or {}
    reference_type = message_reference.get("type")
    forwarded = reference_type == 1
    if forwarded:
        reply_to_id = None
    else:
        reply_to_id = message_reference.get("message_id")

    edited_raw = raw.get("edited_timestamp")
    edited_at = _parse_timestamp(edited_raw) if edited_raw else None

    attachments = raw.get("attachments") or []
    attachment_kinds = tuple(_attachment_kind(item.get("content_type")) for item in attachments)

    mentions: list[tuple[str, str]] = []
    for user in raw.get("mentions") or []:
        mentions.append(("user", str(user.get("id"))))
    for role in raw.get("mention_roles") or []:
        mentions.append(("role", str(role)))
    if raw.get("mention_everyone"):
        mentions.append(("everyone", ""))

    poll_raw = raw.get("poll")
    poll = _parse_poll(poll_raw) if poll_raw else None
    snapshot = _snapshot(raw) if forwarded else {}

    return Message(
        id=str(raw["id"]),
        author_id=str(author.get("id", "")),
        # Webhook の投稿も bot の発言として扱う（ほかのチャンネルの写しなどを、人の発言として数えない。ADR 0035 判断7）
        author_is_bot=bool(author.get("bot", False)) or raw.get("webhook_id") is not None,
        type=int(raw.get("type", 0)),
        content=str(raw.get("content", "")),
        created_at=_parse_timestamp(raw["timestamp"]),
        reply_to_id=str(reply_to_id) if reply_to_id is not None else None,
        reactions=_parse_reactions(raw),
        has_attachments=bool(raw.get("attachments")),
        author_name=str(author.get("global_name") or author.get("username") or ""),
        edited_at=edited_at,
        pinned=bool(raw.get("pinned", False)),
        sticker=bool(raw.get("sticker_items")),
        forwarded=forwarded,
        attachment_kinds=attachment_kinds,
        mentions=tuple(mentions),
        links=find_links(str(raw.get("content", ""))),
        poll=poll,
        attachment_files=(*(_attachment_file(item) for item in attachments if item.get("id") is not None),
                          *(_attachment_file(item, True) for item in snapshot.get("attachments") or [] if item.get("id") is not None)),
        flags=int(raw.get("flags") or 0),
        webhook_id=str(raw["webhook_id"]) if raw.get("webhook_id") else None,
        stickers=tuple(Sticker(str(item["id"]), item.get("name"), item.get("format_type"))
                       for item in (*(raw.get("sticker_items") or []), *(snapshot.get("sticker_items") or [])) if item.get("id") is not None),
        forward_source=ForwardSource(*(str(message_reference[key]) if message_reference.get(key) else None
                                       for key in ("message_id", "channel_id", "guild_id")),
                                     str(snapshot.get("content") or ""),
                                     _parse_timestamp(snapshot["timestamp"]) if snapshot.get("timestamp") else None) if forwarded else None,
    )


_SERVICE_AUTHOR = re.compile(r"<([0-9]{17,20})>\Z")   # \d は全角の数字にも合い、$ は末尾の改行の前にも合うので使わない


def service_webhook_author(message: Message, webhook_ids: Collection[str], known: Mapping[str, str] = {}) -> Message:
    """設定に登録したサービスの Webhook の発言を、名前の末尾の `<Discord のユーザーID>` の人の発言にする（ADR 0061）。
    末尾だけを見る（表示名の途中に書いた ID では成りすませない）。登録していない Webhook の名前は見ない。
    known：名前に ID が無い過去の発言の、発言 → 書いた人（取り込んだ一覧。private.db の webhook_authors）。"""
    if message.webhook_id is None or message.webhook_id not in webhook_ids:
        return message
    match = _SERVICE_AUTHOR.search(message.author_name)
    if match:
        return replace(message, author_id=match.group(1), author_is_bot=False, author_name=message.author_name[:match.start()])
    if message.id in known:
        return replace(message, author_id=known[message.id], author_is_bot=False)
    return message   # 名前に ID が無い発言（サービス自身のお知らせなど）は、bot の発言のまま


def parse_thread(raw: dict, tag_names: dict[str, str], messages: Sequence[Message] = ()) -> Thread:
    thread_metadata = raw.get("thread_metadata") or {}
    create_timestamp = thread_metadata.get("create_timestamp")
    if create_timestamp:
        created_at = _parse_timestamp(create_timestamp)
    else:
        created_at = snowflake_to_datetime(str(raw["id"]))

    tags: list[str] = []
    for tag_id in raw.get("applied_tags") or []:
        tag_id_str = str(tag_id)
        if tag_id_str in tag_names:
            tags.append(tag_names[tag_id_str])

    ordered_messages = tuple(sorted(messages, key=lambda message: message.created_at))
    return Thread(
        id=str(raw["id"]),
        parent_id=str(raw["parent_id"]),
        title=str(raw.get("name", "")),
        tags=tuple(tags),
        created_at=created_at,
        messages=ordered_messages,
        owner_id=str(raw.get("owner_id") or ""),
        archived=bool(thread_metadata.get("archived")),
        locked=bool(thread_metadata.get("locked")),
    )
