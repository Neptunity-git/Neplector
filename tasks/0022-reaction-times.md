---
id: '0022'
title: リアクションを付けた時刻を記録する（reaction_times.py を新しく作り、db.py・purge.py・gateway_events.py
  に足す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- work/neplector/purge.py
- work/neplector/gateway_events.py
- work/neplector/models.py
protected_files:
- work/tests/test_reaction_times.py
human_review: false
expected_outputs:
- work/neplector/reaction_times.py
- work/neplector/db.py
- work/neplector/purge.py
- work/neplector/gateway_events.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0022-a1
attempt: 1
qwen_self_report: success
implementer_report: タスク 0022 を実装した。db.py に pending_reactions（private）と reaction_times（shared）の表と索引を、コメント付きで追加。reaction_times.py
  を新規作成し、emoji_key・reaction_added・reaction_removed・reactions_cleared・settle_pending_reactions
  を実装。purge.py の delete_messages・purge_user に pending_reactions・reaction_times の削除を追加。gateway_events.py
  に MESSAGE_REACTION_ADD/REMOVE/REMOVE_EMOJI/REMOVE_ALL の4つの知らせを追加。受け入れのテスト work/tests/test_reaction_times.py
  は変更していない。
last_changed_files:
- work/neplector/reaction_times.py
- work/neplector/db.py
- work/neplector/purge.py
- work/neplector/gateway_events.py
auto_check: pass
review_reason: 受け入れテスト work/tests/test_reaction_times.py の期待値と reaction_times.py・gateway_events.py・purge.py・db.py
  の実装を突き合わせた。台帳の有無による振り分け、時刻の固定（INSERT OR IGNORE）、除外、2日の期限、取り込み直し後の reaction_times
  整理、削除系の表の追加、知らせ4種の分岐（guild_id 判定つき）が指示どおり。テストは変えられておらず、テストが期待する ID・時刻もそのまま。指示の範囲外の変更はなし（変更は指示された4ファイルのみ）。軽微な指摘として、reactions_cleared
  の絵文字指定の分岐で reaction_removed(..., "") を呼んでいるが user_id が空文字の行は存在せず無害な空振りで、直後の明示的な
  DELETE と重複している。動作には影響しないので、必要なら後で整理する。
claude_review: pass
---
## Instructions

常駐の bot がリアクションの知らせを受けた時刻を記録する（`docs/decisions/0019-facts-before-backfill.md` 判断1）。
**受け入れのテスト `work/tests/test_reaction_times.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `reaction_times.py`（新しく作る）・`db.py`・`purge.py`・`gateway_events.py` の4つだけ。
標準ライブラリだけを使う。

### 1. `db.py`：表を2つ足す

- `PRIVATE_SCHEMA` に `pending_reactions`（まだ台帳に無い発言へのリアクション。台帳に入るまで待たせる）：
  `message_id TEXT NOT NULL, emoji TEXT NOT NULL, user_id TEXT NOT NULL, reacted_at TEXT NOT NULL, PRIMARY KEY (message_id, emoji, user_id)`
- `SHARED_SCHEMA` の `reactions` の表とその索引の後に `reaction_times`（リアクションを付けた時刻。bot が知らせを受けたものだけ。過去の分は無い）：
  列は `pending_reactions` と同じ。加えて `CREATE INDEX IF NOT EXISTS reaction_times_user ON reaction_times (user_id);`
- それぞれ、表の上に1行の SQL のコメント（`-- `）で何の表かを書く

### 2. `reaction_times.py`（新しく作る）

先頭に説明文（「リアクションを付けた時刻の記録（ADR 0019 判断1）。Discord は付けた時刻を後から返さないので、bot が知らせを受けた時刻を残す」の趣旨）。
日時は `at.astimezone(timezone.utc).isoformat()` で文字列にする。「台帳にある」＝ `shared` の `messages` にその `message_id` の行がある。

| 関数 | すること |
|---|---|
| `emoji_key(emoji: dict) -> str` | 絵文字の書き方を、取り込み（`models.py` の `_parse_reactions`）と同じにする：`name = emoji.get("name") or ""`、`emoji.get("id")` が None なら `name`、そうでなければ `f"{name}:{id}"` |
| `reaction_added(private, shared, message_id, emoji, user_id, at, excluded) -> None` | `user_id` が `excluded` に入っていれば何もしない。台帳にあれば、`with shared:` で `reactions` と `reaction_times` の両方に `INSERT OR IGNORE`（時刻は最初のまま）。台帳に無ければ、`with private:` で `pending_reactions` に `INSERT OR IGNORE` |
| `reaction_removed(private, shared, message_id, emoji, user_id) -> None` | その組（発言・絵文字・人）を、`reactions`・`reaction_times`・`pending_reactions` から消す |
| `reactions_cleared(private, shared, message_id, emoji: str \| None) -> None` | `emoji` が None なら、その発言の全部を、そうでなければその絵文字の分を、同じ3つの表から消す |
| `settle_pending_reactions(private, shared, now, excluded) -> int` | 1回の処理の後に呼ぶ。`pending_reactions` の行ごとに：人が `excluded` に入っていれば消す／台帳にあれば `reactions` と `reaction_times`（時刻は待っていた行の `reacted_at`）に `INSERT OR IGNORE` して消し、数える／`reacted_at` が `now` の2日前より古ければ消す（読んでいないチャンネルの発言は、台帳に入らない）／それ以外は残す。最後に、`reactions` に同じ組の無い `reaction_times` の行を消す（bot が止まっていたあいだに外され、取り込み直しで `reactions` から消えたもの）。移した数を返す |

### 3. `purge.py`

- `delete_messages`：`private` の側で、`texts` と同じように `pending_reactions` からもその発言の行を消す。`shared` の側で、`reactions` と同じように `reaction_times` からも消す
- `purge_user`：`with private:` で `pending_reactions` からその人の行を消す。`shared` で、`reactions` と同じように `reaction_times` からもその人の行を消す

### 4. `gateway_events.py`：知らせを4つ足す

どれも `data.get("guild_id")` が `guild_id` のときだけ。発言 ＝ `str(data["message_id"])`、人 ＝ `str(data["user_id"])`、絵文字 ＝ `emoji_key(data["emoji"])`。

| kind | すること |
|---|---|
| `MESSAGE_REACTION_ADD` | `reaction_added(private, shared, 発言, 絵文字, 人, received_at, excluded)` |
| `MESSAGE_REACTION_REMOVE` | `reaction_removed(private, shared, 発言, 絵文字, 人)` |
| `MESSAGE_REACTION_REMOVE_EMOJI` | `reactions_cleared(private, shared, 発言, 絵文字)` |
| `MESSAGE_REACTION_REMOVE_ALL` | `reactions_cleared(private, shared, 発言, None)` |

bot のリアクションも、取り込みと同じく記録する（bot かどうかで分けない）。

### 気をつけること

- テストの ID・時刻を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
