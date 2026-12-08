---
id: '0001'
title: 台帳への書き込み：取り込んだスレッドと発言を private.db と shared.db に書く（ledger.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/models.py
- work/neplector/db.py
- docs/design/data-model.md
human_review: false
expected_outputs:
- work/neplector/ledger.py
- work/tests/test_ledger.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: needs_human
retry_count: 1
attempt: 2
implementer_report: 失敗の原因はテストの期待値の誤りです。テストは `ORDER BY message_id` で取得しているのに、期待値を `("mbot",
  0), ("mblank", 0), ("msys", 0)` の順に書いていました。文字列の辞書順では "mblank" < "mbot" < "msys"
  なので、実際の結果は `[("mblank", 0), ("mbot", 0), ("msys", 0)]` が正しく、実装（ledger.py）は受け入れ条件どおりです。受け入れ条件を弱めず、テストの期待値の並びを実際の並びに直しました。
branch: task/0001-a2
last_changed_files:
- work/neplector/ledger.py
- work/tests/test_ledger.py
review_reason: 'claude がエラーを返しました（利用枠切れの可能性）: Failed to authenticate: OAuth session
  expired and could not be refreshed'
human_approval: approved
---
## Instructions

取り込んだスレッド（`models.Thread`）を、2つの SQLite のファイルに書く関数を、新しいファイル `work/neplector/ledger.py` に書き、
テストを `work/tests/test_ledger.py` に書く。**ほかのファイルは変更しない**。標準ライブラリだけを使う。
表の形は `work/neplector/db.py` の `PRIVATE_SCHEMA`・`SHARED_SCHEMA` を見る（列の名前はそこに書いてあるとおり）。

ファイルの先頭の説明文：`"""台帳への書き込み：取り込んだスレッドと発言を、private.db（本文）と shared.db（本文なし）に書く（ADR 0009・0012）。"""`

`from .models import Thread` を使ってよい。

### 日時と真偽の書き方

- 日時は `value.astimezone(timezone.utc).isoformat()` で書く。例：`datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)` → `"2026-10-01T09:00:00+00:00"`
- 真偽は 0 / 1 の整数で書く

### 1. `save_channel(shared, channel_id: str, kind: str, name: str) -> None`

`channels` に1行書く。同じ `channel_id` がすでにあれば、`kind` と `name` を新しい値で上書きする。`with shared:` の中で書く（トランザクション）。

### 2. `save_threads(private, shared, threads, excluded, now: datetime) -> None`

- `private`・`shared` は `sqlite3.Connection`（`db.open_private`・`db.open_shared` で開いたもの）
- `threads` は `Thread` の並び、`excluded` は除外した人の user_id の集まり（`set[str]` など）、`now` は今の時刻（タイムゾーン付き）
- `private` への書き込みはまとめて `with private:` の中、`shared` への書き込みはまとめて `with shared:` の中で行う

**スレッド**（`threads` の表）：スレッドごとに1行。同じ `thread_id` があれば、全部の列を新しい値で上書きする（`INSERT ... ON CONFLICT(thread_id) DO UPDATE SET ...`）。

- `thread_id` = `thread.id`、`channel_id` = `thread.parent_id`、`created_at` = `thread.created_at`（上の書き方）
- `tags` = `json.dumps(list(thread.tags), ensure_ascii=False)`。例：`("雑談", "質問")` → `'["雑談", "質問"]'`、`()` → `'[]'`
- `owner_id`・`title`：`thread.owner_id` が `excluded` に入っていれば、**どちらも NULL**（立てた人が除外されたら題名を出さない）。
  そうでなければ、`owner_id` は `thread.owner_id`（空文字列なら NULL）、`title` は `thread.title`

**発言**（`messages` の表）：`thread.messages` の発言ごとに1行。

- `message.author_id` が `excluded` に入っている発言は、**どの表にも書かない**（`messages`・`reactions`・`texts` のどれにも）
- 同じ `message_id` があれば、全部の列を新しい値で上書きする
- `thread_id` = `thread.id`、`channel_id` = `thread.parent_id`、`author_id`、`created_at`、`reply_to_id`（None なら NULL）、
  `has_attachments`（0/1）、`length` = `len(message.content)`
- `counted`：次のすべてを満たせば 1、それ以外は 0
  - `not message.author_is_bot`
  - `message.type in (0, 19)`
  - `message.content.strip()` が空でない

**リアクション**（`reactions` の表）：書く発言ごとに、まずその発言の `reactions` の行を全部消してから、
`message.reactions` の各 `Reaction` の `user_ids` の1人ごとに `(message_id, emoji, user_id)` を1行書く。
`user_id` が `excluded` に入っていれば書かない。同じ行が重なったら1行にする（`INSERT OR IGNORE`）。`Reaction.count` は使わない。

**本文**（private の `texts` の表）：`counted` が 1 の発言だけ書く（bot の発言や空の発言の本文は持たない）。

- 新しい発言：`(message_id, thread_id, created_at, content, edited_at=NULL)`
- すでにある発言で、本文が同じ：何も変えない
- すでにある発言で、本文が違う（Discord で編集された）：`content` を新しい本文にし、`edited_at` を `now`（上の書き方）にする

## Acceptance Criteria

- `work/neplector/ledger.py` に `save_channel` と `save_threads` があり、名前と引数が上のとおり
- テストは `tempfile.mkdtemp()` の中に `db.open_private(dir / "private.db")`・`db.open_shared(dir / "shared.db")` で作ったファイルを使う（`:memory:` は使わない）
- テストの発言と スレッドは、次の関数で作る（テストのファイルにそのまま書いてよい。会話の文は架空のものにする）：

```python
from datetime import datetime, timezone
from neplector.models import Message, Reaction, Thread

T0 = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)

def make_message(id, author_id="u1", content="こんにちは", type=0, bot=False, reply_to_id=None, reactions=(), minutes=0):
    return Message(id=id, author_id=author_id, author_is_bot=bot, type=type, content=content,
                   created_at=T0.replace(minute=minutes), reply_to_id=reply_to_id, reactions=tuple(reactions),
                   has_attachments=False)

def make_thread(id="t1", parent_id="c1", messages=(), owner_id="u1", title="週末の予定", tags=()):
    return Thread(id=id, parent_id=parent_id, title=title, tags=tuple(tags), created_at=T0,
                  messages=tuple(messages), owner_id=owner_id)
```

- 次の例をテストで確かめる（`now = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)`）：
  - `make_message("m1")` を1つ持つスレッドを書く → `shared` の `messages` は
    `("m1", "t1", "c1", "u1", "2026-10-01T09:00:00+00:00", None, 1, 0, 5)`（列の順は `db.py` のとおり。`length` は「こんにちは」の5）、
    `private` の `texts` は `("m1", "t1", "2026-10-01T09:00:00+00:00", "こんにちは", None)`
  - 同じスレッドを、`content="こんにちは！"` に変えて、もう一度書く → `texts` の `content` は `"こんにちは！"`、`edited_at` は `"2026-10-02T00:00:00+00:00"`。
    `messages` は1行のままで、`length` は 6
  - 同じ本文のまま、もう一度書く → `edited_at` は NULL のまま（最初の書き込みのあとなら）
  - `bot=True` の発言、`type=7` の発言、`content="   "` の発言 → `messages` には書かれ `counted` は 0、`texts` には書かれない
  - `excluded={"u2"}` で、`author_id="u2"` の発言 → `messages`・`texts`・`reactions` のどれにも無い
  - `reactions=[Reaction("👍", 2, ("u2", "u3")), Reaction("🎉", 1, ("u3",))]` の発言を `excluded={"u2"}` で書く → `reactions` は
    `("m1", "👍", "u3")` と `("m1", "🎉", "u3")` の2行だけ。もう一度 `reactions=[Reaction("🎉", 1, ("u3",))]` で書く → `("m1", "🎉", "u3")` の1行だけになる
  - `owner_id="u2"`・`excluded={"u2"}` のスレッド → `threads` の `owner_id` と `title` は NULL。`owner_id=""` のスレッド → `owner_id` は NULL、`title` はそのまま
  - 同じスレッドを `title="来週の予定"` で書き直す → `threads` は1行のままで、`title` は `"来週の予定"`
  - `tags=("雑談",)` → `threads` の `tags` は `'["雑談"]'`
  - `save_channel(shared, "c1", "forum", "相談")` のあと `save_channel(shared, "c1", "forum", "なんでも相談")` → `channels` は `("c1", "forum", "なんでも相談")` の1行
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
