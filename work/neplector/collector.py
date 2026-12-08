from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Callable

from neplector.models import Message, Thread, is_private_thread, parse_message, parse_thread, snowflake_to_datetime
from neplector.discord_requests import DiscordError


def _last_message_time(raw: dict) -> datetime | None:
    last_message_id = raw.get("last_message_id")
    if last_message_id is None:
        return None
    try:
        return snowflake_to_datetime(str(last_message_id))
    except (ValueError, TypeError):
        return None


def _collect_reactor_user_ids(
    client: Any,
    channel_id: str,
    message_id: str,
    emoji: str,
    burst: bool = False,
) -> tuple[str, ...]:
    user_ids: list[str] = []
    reactors = client.iter_reactors(channel_id, message_id, emoji, burst=True) if burst else client.iter_reactors(channel_id, message_id, emoji)
    for user in reactors:
        if not isinstance(user, dict):
            continue
        if user.get("bot"):
            continue
        uid = user.get("id")
        if uid is None:
            continue
        user_ids.append(str(uid))
    return tuple(user_ids)


def _collect_poll_votes(client: Any, channel_id: str, message: Message) -> tuple[tuple[int, str], ...]:
    """投票の選択肢ごとに、入れた人を問い合わせる（bot は入れない。リアクションと同じ）。"""
    votes: list[tuple[int, str]] = []
    for answer_id, _ in message.poll.answers:
        for user in client.iter_poll_voters(channel_id, message.id, answer_id):
            if isinstance(user, dict) and user.get("id") is not None and not user.get("bot"):
                votes.append((answer_id, str(user["id"])))
    return tuple(votes)


def _build_message(
    client: Any,
    channel_id: str,
    raw: dict,
) -> Message:
    message = parse_message(raw)
    if message.poll is not None:
        message = replace(message, poll=replace(message.poll, votes=_collect_poll_votes(client, channel_id, message)))
    if not message.reactions:
        return message

    new_reactions: list[Any] = []
    for reaction in message.reactions:
        # Discord は、種類を指定しないと普通のリアクションの人だけを返す。スーパーリアクションは別に聞く
        only_burst = reaction.burst_count > 0 and reaction.count <= reaction.burst_count
        reactor_ids = () if only_burst else _collect_reactor_user_ids(client, channel_id, message.id, reaction.emoji)
        burst_ids = _collect_reactor_user_ids(client, channel_id, message.id, reaction.emoji, burst=True) if reaction.burst_count > 0 else ()
        new_reactions.append(replace(reaction, user_ids=reactor_ids, burst_user_ids=burst_ids))
    return replace(message, reactions=tuple(new_reactions))


def _recent_messages(client: Any, channel_id: str, since: datetime | None) -> list[Message]:
    """チャンネル（スレッド）の発言を集める。since があれば、それより古い発言に来たところで止める（差分の取り込み）。"""
    messages: list[Message] = []
    for raw in client.iter_messages(channel_id):
        if not isinstance(raw, dict):
            continue
        if since is not None and parse_message(raw).created_at < since:
            break
        messages.append(_build_message(client, channel_id, raw))
    return messages


def collect_forum_threads(
    client: Any,
    guild_id: str,
    forum_id: str,
    since: datetime | None = None,
    progress: Callable[[str], None] | None = None,
    listed: set[str] | None = None,
) -> list[Thread]:
    """listed：渡すと、Discord の一覧にあったスレッドの ID を足す（消えたスレッドを見つけるため。ADR 0039）。"""
    tag_names = client.get_forum_tags(forum_id)

    raw_by_id: dict[str, dict] = {}
    for raw in client.list_active_threads(guild_id):
        if not isinstance(raw, dict) or is_private_thread(raw):
            continue
        if str(raw.get("parent_id")) != forum_id:
            continue
        tid = str(raw.get("id"))
        raw_by_id.setdefault(tid, raw)

    for raw in client.list_archived_threads(forum_id):
        if not isinstance(raw, dict):
            continue
        if str(raw.get("parent_id")) != forum_id:
            continue
        tid = str(raw.get("id"))
        raw_by_id.setdefault(tid, raw)

    if listed is not None:
        listed.update(raw_by_id)

    threads: list[Thread] = []
    for number, (tid, raw) in enumerate(raw_by_id.items(), start=1):
        if since is not None:
            if raw.get("thread_metadata", {}).get("create_timestamp"):
                created_at = parse_thread(raw, {}).created_at
            else:
                created_at = snowflake_to_datetime(tid)
            if created_at < since:
                last_time = _last_message_time(raw)
                if last_time is not None and last_time < since:
                    continue

        messages = _recent_messages(client, tid, since)

        thread = parse_thread(raw, tag_names, messages)
        threads.append(thread)
        if progress is not None:
            progress(f"スレッド {number}/{len(raw_by_id)}: 発言 {len(messages)}件")

    threads.sort(key=lambda t: t.created_at)
    return threads


def collect_text_channel(
    client: Any,
    guild_id: str,
    channel_id: str,
    progress: Callable[[str], None] | None = None,
    since: datetime | None = None,
    listed: set[str] | None = None,
) -> list[Thread]:
    """テキストチャンネルを集める。チャンネル本体の発言を1つのスレッド（タイトルは「#チャンネル名」）にし、
    チャンネルの中のスレッド（アクティブとアーカイブ済み）も、それぞれ1つのスレッドにする。
    招かれた人だけが見えるスレッドは読まない（ADR 0039）。listed は collect_forum_threads と同じ。"""
    info = client.get_channel(channel_id)
    name = str(info.get("name", channel_id)) if isinstance(info, dict) else channel_id
    messages = _recent_messages(client, channel_id, since)
    main = Thread(
        id=channel_id,
        parent_id=channel_id,
        title=f"#{name}",
        tags=(),
        created_at=snowflake_to_datetime(channel_id),
        messages=tuple(sorted(messages, key=lambda m: m.created_at)),
    )
    if progress is not None:
        progress(f"#{name}: 発言 {len(messages)}件")

    raw_by_id: dict[str, dict] = {}
    for raw in client.list_active_threads(guild_id):
        if isinstance(raw, dict) and str(raw.get("parent_id")) == channel_id and not is_private_thread(raw):
            raw_by_id.setdefault(str(raw.get("id")), raw)
    try:
        for raw in client.list_archived_threads(channel_id):
            if isinstance(raw, dict) and str(raw.get("parent_id")) == channel_id:
                raw_by_id.setdefault(str(raw.get("id")), raw)
    except DiscordError:
        pass  # アーカイブ済みスレッドの一覧を読めないチャンネルは、アクティブなスレッドだけにする

    if listed is not None:
        listed.update(raw_by_id)
    threads = [main]
    for tid, raw in raw_by_id.items():
        last = _last_message_time(raw)
        if since is not None and last is not None and last < since:
            continue   # しばらく発言の無いスレッドは、取り直さない
        thread_messages = _recent_messages(client, tid, since)
        threads.append(parse_thread(raw, {}, thread_messages))
        if progress is not None:
            progress(f"#{name} のスレッド: 発言 {len(thread_messages)}件")
    threads.sort(key=lambda t: t.created_at)
    return threads
