"""メンバーとロールの記録：Discord のサーバーのメンバーとロールの一覧を、shared.db の名簿に書く（ADR 0014）。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class MemberChanges:
    members: int                 # 記録の対象の人数（bot と除外した人を除く）
    roles: int                   # 今あるロールの数（@everyone を除く。roles の active = 1 の数）
    membership_recorded: bool    # membership_snapshots に新しく記録したか
    roles_recorded: bool         # role_snapshots に新しく記録したか


def _display_name(m: dict) -> str:
    for value in (m.get("nick"), m["user"].get("global_name"), m["user"].get("username")):
        if value:
            return value
    return ""


def _avatar_url(m: dict) -> str | None:
    """サーバーごとのアバターがあればそれ、無ければその人のアバター（URL は discord_shapes が discord.py から取る）。"""
    return m.get("avatar_url") or m["user"].get("avatar_url")


def _joined_at(m: dict) -> str | None:
    raw = m.get("joined_at")
    if not raw:
        return None
    return datetime.fromisoformat(raw).astimezone(timezone.utc).isoformat()


def _earlier(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if a <= b else b


def record_members(
    shared: sqlite3.Connection,
    members: list[dict],
    roles: list[dict],
    guild_id: str,
    excluded: set[str],
    now: datetime,
    first_server: bool = True,
) -> MemberChanges:
    """1つのサーバーの分を記録する（ADR 0035 判断4）。first_server：最初のサーバーか。
    最初のサーバーは、members の名前などを決め、サーバーの印の無い古い記録を自分のものにする。"""
    now_str = now.astimezone(timezone.utc).isoformat()

    # 1. ロール
    current_role_ids: set[str] = set()
    role_rows: list[tuple[str, str, int]] = []
    for r in roles:
        if r["id"] == guild_id:
            continue
        current_role_ids.add(r["id"])
        role_rows.append((r["id"], r["name"], r["position"]))

    # 2. 名簿
    member_rows: list[tuple[str, str, str | None, int, str | None, str | None]] = []
    for m in members:
        user_id = m["user"]["id"]
        if user_id in excluded:
            continue
        is_bot = 1 if m["user"].get("bot") else 0
        first_msg = shared.execute(
            "SELECT MIN(created_at) FROM messages WHERE author_id = ? AND counted = 1", (user_id,)
        ).fetchone()[0]
        existing = shared.execute(
            "SELECT first_message_at FROM members WHERE user_id = ?", (user_id,)
        ).fetchone()
        current_first = existing[0] if existing else None
        member_rows.append((
            user_id,
            _display_name(m),
            _avatar_url(m),
            is_bot,
            _joined_at(m),
            _earlier(first_msg, current_first),
        ))

    # 3. 記録の対象の人（bot と除外した人を除く）
    target_ids: set[str] = set()
    for m in members:
        user_id = m["user"]["id"]
        if user_id in excluded or m["user"].get("bot"):
            continue
        target_ids.add(user_id)

    with shared:
        if first_server:   # サーバーの印を付ける前からある記録は、最初のサーバーのもの
            shared.execute("UPDATE roles SET guild_id = ? WHERE guild_id IS NULL", (guild_id,))
            shared.execute("UPDATE membership_snapshots SET guild_id = ? WHERE guild_id = ''", (guild_id,))
            shared.execute("UPDATE scheduled_events SET guild_id = ? WHERE guild_id IS NULL", (guild_id,))
        for role_id, name, position in role_rows:
            shared.execute(
                """INSERT INTO roles (role_id, name, position, active, guild_id) VALUES (?, ?, ?, 1, ?)
                   ON CONFLICT(role_id) DO UPDATE SET name = excluded.name, position = excluded.position, active = 1, guild_id = excluded.guild_id""",
                (role_id, name, position, guild_id),
            )
        placeholders = ",".join("?" for _ in current_role_ids)
        shared.execute(   # ほかのサーバーのロールには触らない
            f"UPDATE roles SET active = 0 WHERE guild_id = ? AND role_id NOT IN ({placeholders})", (guild_id, *current_role_ids)
        )

        conflict = ("""DO UPDATE SET display_name = excluded.display_name, avatar_url = excluded.avatar_url, is_bot = excluded.is_bot,
                       joined_at = excluded.joined_at, first_message_at = excluded.first_message_at"""
                    if first_server else "DO UPDATE SET first_message_at = excluded.first_message_at")
        for row in member_rows:
            shared.execute(
                f"""INSERT INTO members (user_id, display_name, avatar_url, is_bot, joined_at, first_message_at)
                    VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id) {conflict}""",
                row,
            )
            shared.execute(
                "INSERT OR REPLACE INTO member_servers (guild_id, user_id, display_name, avatar_url, joined_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, row[0], row[1], row[2], row[4]),
            )
        placeholders = ",".join("?" for _ in member_rows)
        shared.execute(   # サーバーを抜けた人の行を消す
            f"DELETE FROM member_servers WHERE guild_id = ? AND user_id NOT IN ({placeholders})", (guild_id, *(row[0] for row in member_rows))
        )

        membership_recorded = False
        roles_recorded = False

        if target_ids:
            # 4. メンバーの記録（サーバーごとに、前回と比べる）
            latest = shared.execute("SELECT MAX(recorded_at) FROM membership_snapshots WHERE guild_id = ?", (guild_id,)).fetchone()[0]
            if latest is None:
                changed = True
            else:
                prev = {row[0] for row in shared.execute(
                    "SELECT user_id FROM membership_snapshots WHERE guild_id = ? AND recorded_at = ?", (guild_id, latest))}
                changed = prev != target_ids
            if changed:
                shared.executemany(
                    "INSERT INTO membership_snapshots (recorded_at, user_id, guild_id) VALUES (?, ?, ?)",
                    [(now_str, uid, guild_id) for uid in sorted(target_ids)],
                )
                membership_recorded = True

            # 5. ロール の記録
            pairs: set[tuple[str, str]] = set()
            for m in members:
                user_id = m["user"]["id"]
                if user_id not in target_ids:
                    continue
                for role_id in m.get("roles", []):
                    if role_id in current_role_ids:
                        pairs.add((user_id, role_id))

            # どのサーバーの記録かは、ロールで分かる
            latest = shared.execute(
                "SELECT MAX(s.recorded_at) FROM role_snapshots s JOIN roles r ON r.role_id = s.role_id WHERE r.guild_id = ?", (guild_id,)).fetchone()[0]
            if latest is None:
                changed = bool(pairs)
            else:
                prev = {tuple(row) for row in shared.execute(
                    "SELECT s.user_id, s.role_id FROM role_snapshots s JOIN roles r ON r.role_id = s.role_id WHERE s.recorded_at = ? AND r.guild_id = ?",
                    (latest, guild_id))}
                changed = prev != pairs
            if changed and pairs:
                shared.executemany(
                    "INSERT INTO role_snapshots (recorded_at, user_id, role_id) VALUES (?, ?, ?)",
                    [(now_str, uid, rid) for uid, rid in sorted(pairs)],
                )
                roles_recorded = True

    active_roles = shared.execute("SELECT COUNT(*) FROM roles WHERE active = 1 AND guild_id = ?", (guild_id,)).fetchone()[0]
    return MemberChanges(
        members=len(target_ids),
        roles=active_roles,
        membership_recorded=membership_recorded,
        roles_recorded=roles_recorded,
    )
