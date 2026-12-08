"""サーバーそのものの事実：名前・アイコン・カスタム絵文字（ADR 0039）。メンバーの記録と同じ30分ごとに取る。

ファイルは持たない。絵文字の画像は、ID から Discord の URL で取れる。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .discord_requests import DiscordError


def record_server_facts(client: Any, shared: sqlite3.Connection, guild_id: str, voice_channel_ids: tuple[str, ...] = ()) -> None:
    """読めないときは前の記録のまま。名簿の記録を止めない。voice_channel_ids：名前を残すボイスチャンネル。"""
    try:
        guild, emojis = client.get_guild(guild_id), client.list_emojis(guild_id)
        channels = client.list_guild_channels(guild_id) if voice_channel_ids else []
    except DiscordError:
        return
    with shared:
        shared.execute("DELETE FROM voice_channels WHERE guild_id = ?", (guild_id,))
        for channel in channels:
            if str(channel.get("id")) in voice_channel_ids:
                shared.execute("INSERT OR REPLACE INTO voice_channels (channel_id, guild_id, name, category_id) VALUES (?, ?, ?, ?)",
                               (str(channel["id"]), guild_id, str(channel.get("name") or channel["id"]), str(channel["parent_id"]) if channel.get("parent_id") else None))
        shared.execute("INSERT OR REPLACE INTO servers (guild_id, name, icon_url) VALUES (?, ?, ?)",
                       (guild_id, str(guild.get("name") or guild_id), guild.get("icon_url")))
        shared.execute("DELETE FROM emojis WHERE guild_id = ?", (guild_id,))
        for emoji in emojis:
            if emoji.get("id") is None:
                continue
            shared.execute("INSERT OR REPLACE INTO emojis (emoji_id, guild_id, name, animated, available) VALUES (?, ?, ?, ?, ?)",
                           (str(emoji["id"]), guild_id, str(emoji.get("name") or ""), int(bool(emoji.get("animated"))),
                            int(emoji.get("available", True))))
