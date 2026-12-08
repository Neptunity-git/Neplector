"""discord.py の部品を、今のアプリが使う辞書の形（Discord から届いたままの形）に変える（ADR 0046 判断2・docs/design/discord-py-mapping.md）。

discord は import しない。部品の公開の項目を読むだけ。返すのは、アプリが読むキーだけ。
"""

from __future__ import annotations


def _id(value) -> str | None:
    return str(value) if value is not None else None


def _time(value) -> str | None:
    return value.isoformat() if value is not None else None


def _url(asset) -> str | None:
    """アイコン・アバターの画像の URL（discord.py の Asset.url。URL の決まりは discord.py に任せる）。無ければ None。"""
    return asset.url if asset is not None else None


def emoji(value) -> dict | None:
    """リアクション・投票の選択肢の絵文字。普通の絵文字は文字で来ることがある。"""
    if value is None:
        return None
    if isinstance(value, str):
        return {"id": None, "name": value}
    return {"id": _id(value.id), "name": value.name}


def user(u) -> dict:
    return {"id": str(u.id), "username": u.name, "global_name": u.global_name, "avatar_url": _url(u.avatar), "bot": bool(u.bot)}


def _attachment(a) -> dict:
    return {"id": str(a.id), "filename": a.filename, "content_type": a.content_type, "size": a.size, "url": a.url,
            "width": a.width, "height": a.height, "duration_secs": a.duration, "title": a.title,
            "flags": 8 if a.is_spoiler() else 0}   # 今のアプリが見るのは、伏せ字の印（8）だけ


def _sticker(s) -> dict:
    return {"id": str(s.id), "name": s.name, "format_type": s.format.value}


def _reference(r) -> dict | None:
    if r is None:
        return None
    return {"type": r.type.value, "message_id": _id(r.message_id), "channel_id": _id(r.channel_id), "guild_id": _id(r.guild_id)}


def _snapshot(s) -> dict:
    """転送された発言の中身。"""
    return {"message": {"content": s.content, "timestamp": _time(s.created_at),
                        "attachments": [_attachment(a) for a in s.attachments],
                        "sticker_items": [_sticker(item) for item in s.stickers]}}


def _poll(p) -> dict | None:
    if p is None:
        return None
    return {"question": {"text": p.question},
            "answers": [{"answer_id": a.id, "poll_media": {"text": a.text, "emoji": emoji(a.emoji)}} for a in p.answers],
            "expiry": _time(p.expires_at), "allow_multiselect": bool(p.multiple)}


def message(m) -> dict:
    shaped = {
        "id": str(m.id),
        "channel_id": str(m.channel.id),
        "guild_id": str(m.guild.id) if m.guild is not None else None,
        "author": user(m.author),
        "webhook_id": _id(m.webhook_id),
        "type": m.type.value,
        "content": m.content,
        "timestamp": _time(m.created_at),
        "edited_timestamp": _time(m.edited_at),
        "pinned": bool(m.pinned),
        "flags": m.flags.value,
        "mention_everyone": bool(m.mention_everyone),
        "mentions": [{"id": str(u.id)} for u in m.mentions],
        "mention_roles": [str(r.id) for r in m.role_mentions],
        "message_reference": _reference(m.reference),
        "message_snapshots": [_snapshot(s) for s in m.message_snapshots],
        "attachments": [_attachment(a) for a in m.attachments],
        "sticker_items": [_sticker(s) for s in m.stickers],
        "reactions": [{"emoji": emoji(r.emoji), "count": r.count, "count_details": {"burst": r.burst_count}} for r in m.reactions],
        "poll": _poll(m.poll),
    }
    if hasattr(m.author, "nick"):   # サーバーのメンバー（discord.py の Member）
        shaped["member"] = {"nick": m.author.nick, "avatar_url": _url(m.author.guild_avatar), "joined_at": _time(m.author.joined_at)}
    return shaped


def thread(t) -> dict:
    return {"id": str(t.id), "guild_id": str(t.guild.id), "parent_id": _id(t.parent_id), "name": t.name, "owner_id": _id(t.owner_id),
            "type": t.type.value, "last_message_id": _id(t.last_message_id), "applied_tags": [str(tag.id) for tag in t.applied_tags],
            "thread_metadata": {"archived": bool(t.archived), "locked": bool(t.locked), "create_timestamp": _time(t.created_at)}}


def _tag(tag) -> dict:
    """フォーラムのタグ。Discord から届く形と同じく、カスタム絵文字は ID だけで、名前は空にする。"""
    custom = tag.emoji is not None and tag.emoji.id is not None
    return {"id": str(tag.id), "name": tag.name,
            "emoji_id": str(tag.emoji.id) if custom else None,
            "emoji_name": tag.emoji.name if tag.emoji is not None and not custom else None}


def channel(c) -> dict:
    overwrites = []
    for target, overwrite in c.overwrites.items():
        allow, deny = overwrite.pair()
        overwrites.append({"id": str(target.id), "allow": str(allow.value), "deny": str(deny.value)})
    shaped = {"id": str(c.id), "guild_id": str(c.guild.id), "type": c.type.value, "name": c.name, "position": c.position,
              "parent_id": _id(c.category_id), "permission_overwrites": overwrites}
    if hasattr(c, "available_tags"):   # フォーラム・メディアのチャンネル
        shaped["available_tags"] = [_tag(tag) for tag in c.available_tags]
    return shaped


def guild(g) -> dict:
    return {"id": str(g.id), "name": g.name, "icon_url": _url(g.icon)}


def role(r) -> dict:
    return {"id": str(r.id), "name": r.name, "position": r.position, "permissions": str(r.permissions.value)}


def member(m) -> dict:
    """discord.py の roles には @everyone（ID がサーバーと同じロール）が入るが、Discord から届く形には無いので除く。"""
    return {"user": user(m), "nick": m.nick, "avatar_url": _url(m.guild_avatar), "joined_at": _time(m.joined_at),
            "roles": [str(r.id) for r in m.roles if r.id != m.guild.id]}


def guild_emoji(e) -> dict:
    return {"id": str(e.id), "name": e.name, "animated": bool(e.animated), "available": bool(e.available)}


def scheduled_event(e) -> dict:
    return {"id": str(e.id), "guild_id": _id(e.guild_id), "channel_id": _id(e.channel_id), "creator_id": _id(e.creator_id),
            "name": e.name, "entity_metadata": {"location": e.location} if e.location is not None else None,
            "scheduled_start_time": _time(e.start_time), "scheduled_end_time": _time(e.end_time), "status": e.status.value}


# ---- 知らせ（ゲートウェイ）の中身。gateway_events.py が読むキーだけ（docs/design/discord-py-mapping.md の2） ----


def guild_create(g) -> dict:
    """つないだとき（GUILD_CREATE）。今ボイスに居る人は、メンバーを覚えていなくても、ボイスチャンネルの voice_states にある。"""
    voice_states = [{"user_id": str(user_id), "channel_id": str(c.id)}
                    for c in g.channels for user_id in (getattr(c, "voice_states", None) or {})]
    return {"id": str(g.id), "voice_states": voice_states,
            "guild_scheduled_events": [scheduled_event(e) for e in g.scheduled_events],
            "threads": [thread(t) for t in g.threads]}


def voice_state(member, after) -> dict:
    return {"guild_id": str(member.guild.id), "user_id": str(member.id),
            "channel_id": str(after.channel.id) if after.channel is not None else None,
            "member": {"user": {"bot": bool(member.bot)}}}


def reaction(p) -> dict:
    """リアクションが付いた・外された（discord.py の RawReactionActionEvent）。外されたときは member が無い。"""
    return {"guild_id": _id(p.guild_id), "message_id": str(p.message_id), "user_id": str(p.user_id), "emoji": emoji(p.emoji),
            "burst": bool(p.burst), "member": {"user": {"bot": bool(p.member.bot)}} if p.member is not None else None}


def reaction_clear_emoji(p) -> dict:
    return {"guild_id": _id(p.guild_id), "message_id": str(p.message_id), "emoji": emoji(p.emoji)}


def reaction_clear(p) -> dict:
    return {"guild_id": _id(p.guild_id), "message_id": str(p.message_id)}


def message_delete(p) -> dict:
    return {"id": str(p.message_id), "guild_id": _id(p.guild_id)}


def bulk_delete(p) -> dict:
    return {"ids": sorted(str(message_id) for message_id in p.message_ids), "guild_id": _id(p.guild_id)}


def thread_delete(p) -> dict:
    return {"id": str(p.thread_id), "guild_id": _id(p.guild_id)}


def channel_delete(c) -> dict:
    return {"id": str(c.id), "guild_id": str(c.guild.id)}


def poll_vote(p) -> dict:
    return {"message_id": str(p.message_id), "answer_id": p.answer_id, "user_id": str(p.user_id), "guild_id": _id(p.guild_id)}
