"""スラッシュコマンド `/neplector optout`（記録から外れる）・`optin`（戻る）。ADR 0004 判断2・0011 判断2。
外れる・戻るのは、コマンドを打った本人だけ（本人の ID は Discord が付ける。引数で人は指定できない）。運営者が外した人は、コマンドでは戻れない。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Collection

from .private_state import add_excluded, remove_excluded
from .purge import purge_user

OPTED_OUT = ("✅ 外しました。これからのあなたの発言は記録せず、AI にも渡しません。\n"
             "これまでの記録（発言・AI の読み取り・リアクションなど）も消しました。このサーバーのサービスが自分で持っている分も、まもなく消えます。\n"
             "戻りたくなったら `/neplector optin` です。")
ALREADY_OUT = "すでに外れています。戻るときは `/neplector optin` です。"
ADMIN_OUT = "すでに外れています（運営者の設定です）。"
OPTED_IN = ("✅ 戻しました。これからの発言を、また記録します。"
            "外れていたあいだに消した記録は戻りません（戻る前の7日ほどの発言は、記録に戻ることがあります）。")
NOT_OUT = "外れていません。外れるときは `/neplector optout` です。"
ADMIN_NO_RETURN = "運営者の設定で外れているため、このコマンドでは戻れません。運営者に伝えてください。"
WRONG_GUILD = "このコマンドは、Neplector が動いているサーバーの中で使ってください。"


def handle_command(sub: str, guild_id, user_id, guild_ids: str | Collection[str], private: sqlite3.Connection,
                   shared: sqlite3.Connection, now: datetime) -> str:
    """`/neplector optout`・`optin`（sub）を、打った人（user_id）について処理して、返事の文を返す。
    外れるのは1回で、どのサーバーの分にも効く（ADR 0035 判断1）。"""
    if str(guild_id) not in ({guild_ids} if isinstance(guild_ids, str) else set(guild_ids)):
        return WRONG_GUILD
    if sub not in ("optout", "optin"):
        raise ValueError(f"知らないサブコマンドです: {sub}")
    user_id = str(user_id)

    row = private.execute("SELECT source FROM excluded WHERE user_id = ?", (user_id,)).fetchone()
    source = row[0] if row is not None else None

    if sub == "optout":
        if source is not None:
            return ALREADY_OUT if source == "command" else ADMIN_OUT
        add_excluded(private, user_id, "command", now)
        purge_user(private, shared, user_id)
        return OPTED_OUT

    if source is None:
        return NOT_OUT
    if source != "command":
        return ADMIN_NO_RETURN
    remove_excluded(private, user_id)
    return OPTED_IN
