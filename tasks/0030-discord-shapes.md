---
id: '0030'
title: discord.py の部品を、今のアプリが使う辞書の形に変える係（discord_shapes.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/design/discord-py-mapping.md
protected_files:
- work/tests/test_discord_shapes_messages.py
- work/tests/test_discord_shapes_server.py
human_review: false
expected_outputs:
- work/neplector/discord_shapes.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
attempt: 0
qwen_self_report: unavailable
implementer_report: 'Ollama がエラーを返しました（HTTP 500）（待って読み込み直しましたが、また失敗しました）: {"error":"llama-server
  process has terminated: exit status 0xc0000409: The system detected an overrun of
  a stack-based buffer in this application. This overrun could potentially allow a
  malicious user to gain control of this application.: CUDA error: shared object initialization
  failed\nCUDA error"}'
resolution: Ollama が CUDA の初期化に失敗して Qwen に渡せなかったため（10/31 と同じ。PC の再起動が要る）、発案者の指示で Claude が直接書いた（コミット
  8d20c5c。docs/direct-work.md）。受け入れのテストは変えていない。Windows・Linux とも全838件が通る
---
## Instructions

Discord とのやりとりを discord.py に置き換える（ADR 0046）。discord.py は Discord のデータを自分の部品（`Message`・`Thread` など）にして渡すが、
今のアプリは Discord から届いたままの辞書を読んでいる。その間に置く「変換係」を作る。作るのは新しいファイル `work/neplector/discord_shapes.py` だけ。

**受け入れのテスト `work/tests/test_discord_shapes_messages.py`・`test_discord_shapes_server.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。
どの項目をどこから取るかの表は `docs/design/discord-py-mapping.md` の3。

### 決まり（全部の関数に共通）

- **`discord` を import しない**。部品の項目を読むだけにする（テストは同じ名前の項目を持つ架空の部品で確かめる）。標準ライブラリも要らない
- ID は `str(…)`。ID が `None` なら `None` のまま（`"None"` にしない）
- 日時は `.isoformat()`。`None` なら `None`
- 種類（discord.py の列挙）は `.value` の数
- 画像（アイコン・アバター）は `.key`。部品が `None` なら `None`
- 返すのは、下に書いたキーだけ。足しも減らしもしない

ファイルの先頭：

```python
"""discord.py の部品を、今のアプリが使う辞書の形（Discord から届いたままの形）に変える（ADR 0046 判断2・docs/design/discord-py-mapping.md）。

discord は import しない。部品の公開の項目を読むだけ。返すのは、アプリが読むキーだけ。
"""

from __future__ import annotations
```

小さな下請けの関数（名前は `_` で始める）を作ってよい。

### 1. 絵文字（リアクション・投票の選択肢）

`emoji(value)`：`None` → `None`。文字（`str`）→ `{"id": None, "name": 文字}`。それ以外 → `{"id": ID, "name": value.name}`（ID は `value.id`。`None` もある）

### 2. 人：`user(u) -> dict`

`{"id", "username": u.name, "global_name": u.global_name, "avatar": u.avatar の key, "bot": bool(u.bot)}`

### 3. 発言：`message(m) -> dict`

キーは、この順で：

| キー | 値 |
|---|---|
| `id` | `m.id` |
| `channel_id` | `m.channel.id` |
| `guild_id` | `m.guild` が `None` なら `None`、ほかは `m.guild.id` |
| `author` | `user(m.author)` |
| `webhook_id` | `m.webhook_id`（ID の決まり） |
| `type` | `m.type.value` |
| `content` | `m.content` |
| `timestamp` | `m.created_at` |
| `edited_timestamp` | `m.edited_at` |
| `pinned` | `bool(m.pinned)` |
| `flags` | `m.flags.value` |
| `mention_everyone` | `bool(m.mention_everyone)` |
| `mentions` | `m.mentions` の人ごとに `{"id": …}` |
| `mention_roles` | `m.role_mentions` のロールごとに ID の文字 |
| `message_reference` | `m.reference` が `None` なら `None`。ほかは `{"type": reference.type.value, "message_id", "channel_id", "guild_id"}`（3つの ID は ID の決まり） |
| `message_snapshots` | `m.message_snapshots` の1つごとに `{"message": {"content", "timestamp": created_at, "attachments", "sticker_items"}}`（添付・ステッカーは下と同じ形） |
| `attachments` | `m.attachments` の1つごとに、下の添付の形 |
| `sticker_items` | `m.stickers` の1つごとに `{"id", "name", "format_type": format.value}` |
| `reactions` | `m.reactions` の1つごとに `{"emoji": emoji(r.emoji), "count": r.count, "count_details": {"burst": r.burst_count}}` |
| `poll` | `m.poll` が `None` なら `None`。ほかは下の投票の形 |

さらに、**`m.author` に `nick` という項目があるときだけ**（サーバーのメンバーのとき）、キー `member` を足す：
`{"nick": author.nick, "avatar": author.guild_avatar の key, "joined_at": author.joined_at}`。`hasattr(m.author, "nick")` で見分ける。

添付の形：`{"id", "filename", "content_type", "size", "url", "width", "height", "duration_secs": a.duration, "title", "flags"}`。
`flags` は、`a.is_spoiler()`（メソッド。呼ぶ）が真なら `8`、偽なら `0`。

投票の形：`{"question": {"text": poll.question}, "answers": [...], "expiry": poll.expires_at, "allow_multiselect": bool(poll.multiple)}`。
`answers` は選択肢ごとに `{"answer_id": a.id, "poll_media": {"text": a.text, "emoji": emoji(a.emoji)}}`（`answer_id` は数のまま。文字にしない）。

### 4. スレッド：`thread(t) -> dict`

`{"id", "guild_id": t.guild.id, "parent_id", "name", "owner_id", "type": t.type.value, "last_message_id", "applied_tags": [タグの ID の文字…], "thread_metadata": {"archived": bool, "locked": bool, "create_timestamp": t.created_at}}`

`applied_tags` は `t.applied_tags`（タグの部品）の `id` を文字にしたもの。

### 5. チャンネル：`channel(c) -> dict`

`{"id", "guild_id": c.guild.id, "type": c.type.value, "name", "position", "parent_id": c.category_id, "permission_overwrites": [...]}`

- `permission_overwrites`：`c.overwrites`（辞書。鍵は相手、値は上書き）の順に `{"id": 相手.id の文字, "allow": 文字, "deny": 文字}`。
  `allow, deny = 上書き.pair()` で、それぞれの `.value` を `str()` にする
- `c` に `available_tags` という項目があるときだけ（フォーラム）、キー `available_tags` を足す。タグごとに
  `{"id", "name", "emoji_id", "emoji_name"}`。**Discord から届く形に合わせる**：
  - タグの `emoji` が `None` → 両方 `None`
  - `emoji.id` が `None`（普通の絵文字）→ `emoji_id` は `None`、`emoji_name` は `emoji.name`
  - `emoji.id` がある（カスタム絵文字）→ `emoji_id` は ID の文字、**`emoji_name` は `None`**

例：`emoji=NS(id=703, name="done")` → `{"emoji_id": "703", "emoji_name": None}`

### 6. サーバー・ロール・メンバー・絵文字・イベント

- `guild(g)`：`{"id", "name", "icon": g.icon の key}`
- `role(r)`：`{"id", "name", "position", "permissions": str(r.permissions.value)}`
- `member(m)`：`{"user": user(m), "nick", "avatar": m.guild_avatar の key, "joined_at", "roles": [...]}`。
  `roles` は `m.roles` の ID の文字。ただし **`id` が `m.guild.id` と同じロール（@everyone）は入れない**
- `guild_emoji(e)`：`{"id", "name", "animated": bool, "available": bool}`
- `scheduled_event(e)`：`{"id", "guild_id", "channel_id", "creator_id", "name", "entity_metadata", "scheduled_start_time": e.start_time, "scheduled_end_time": e.end_time, "status": e.status.value}`。
  `entity_metadata` は、`e.location` が `None` なら `None`、ほかは `{"location": e.location}`

### 7. コマンド：`interaction(i) -> dict`

`{"id", "token": i.token, "application_id", "type": i.type.value, "guild_id", "data": i.data（None なら {}）}` に、
`i.guild_id` が `None` でなければ `"member": {"user": {"id": i.user.id の文字}}`、`None` なら `"user": {"id": …}` を足す。
`data` は中身をいじらず、そのまま入れる。

### 気をつけること

- テストの値・期待している形を作り替えない
- ログは書かない。print もしない
- ほかのファイルは変えない（使う側へのつなぎは Claude が行う）
