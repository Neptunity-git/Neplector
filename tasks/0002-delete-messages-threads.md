---
id: '0002'
title: Discord で消された発言・スレッドを、2つのファイルから消す（purge.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- docs/design/data-model.md
human_review: false
expected_outputs:
- work/neplector/purge.py
- work/tests/test_purge_deleted.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 0
attempt: 1
implementer_report: work/neplector/purge.py に _chunks・delete_messages・delete_thread
  を、work/tests/test_purge_deleted.py に受け入れ条件の検証テストを追加しました。private を先に、そのあと shared
  を with 文の中で消す順番にしています。
branch: task/0002-a1
last_changed_files:
- work/neplector/purge.py
- work/tests/test_purge_deleted.py
review_reason: purge.py に _chunks・delete_messages・delete_thread があり、名前と引数は指示どおり。private
  を先に with 文で消し、そのあと shared を with 文で消す順。shared の消す表は docs/design/data-model.md の「Discord
  で発言が消された」「スレッドが消された」の行と一致し、reply_to_id と labels.target_message_id は NULL にして印の行は残す。テストは受け入れ条件の例（m1
  削除、空リストで変化なし、t1 削除で t2 残り、texts だけの m9 も消える、_chunks の 500・500・200）を実際に検証している。差分は新規の
  2 ファイルだけ。標準ライブラリのみ。軽微な点として、テストは tempfile.mkdtemp() ではなく TemporaryDirectory() を使っている（中身は同じ一時ディレクトリで、後片付けも付く）。このレビューでは
  Bash が使えず、テストの再実行は確認していない（実装側の報告は 177 件 OK）。
---
## Instructions

Discord で消された発言とスレッドを、Neplector の記録からも消す関数を、新しいファイル `work/neplector/purge.py` に書き、
テストを `work/tests/test_purge_deleted.py` に書く。**ほかのファイルは変更しない**。標準ライブラリだけを使う。
表の形は `work/neplector/db.py` の `PRIVATE_SCHEMA`・`SHARED_SCHEMA` を見る。消すものの一覧は `docs/design/data-model.md` の
「除外・削除・期限のときに消すもの」の表。

ファイルの先頭の説明文：`"""記録を消す：Discord で消された発言・スレッド（ADR 0004 判断5）、外れた人（ADR 0004・0011）。"""`

`private`・`shared` は `sqlite3.Connection`（`db.open_private`・`db.open_shared` で開いたもの）。
**`private` を先に**、`with private:` の中で消し、そのあと `shared` を `with shared:` の中で消す（途中で止まっても、もう一度呼べば消し終わる順番）。

### 1. `delete_messages(private, shared, message_ids) -> None`

`message_ids` は消す発言の ID の並び（空なら何もしない）。

- private：`texts` の、その発言の行を消す
- shared：
  - 行ごと消す：`messages`・`reactions`・`labels`（`message_id` がその発言）・`segment_messages`・`topic_mentions`・`event_mentions`（どれも `message_id` がその発言の行）
  - 空にする（NULL）：ほかの発言の `messages.reply_to_id` がその発言を指していれば NULL。`labels.target_message_id` がその発言を指していれば NULL（その印の行は残す）

`message_ids` が多いときに備えて、SQL の `IN (?, ?, …)` は 500 件ずつに分けて実行する（SQLite の変数の数の上限のため）。
この分け方を、ほかの関数からも使えるように、`_chunks(items, size=500)`（リストのリストを返す）として書く。

### 2. `delete_thread(private, shared, thread_id: str) -> None`

- 消す発言：shared の `messages` で `thread_id` がそれの発言と、private の `texts` で `thread_id` がそれの発言（どちらかにあれば消す）。
  これらを `delete_messages` と同じように消す（`delete_messages` を呼んでよい）
- shared の `threads` の、そのスレッドの行を消す

## Acceptance Criteria

- `work/neplector/purge.py` に `delete_messages`・`delete_thread`・`_chunks` があり、名前と引数が上のとおり
- テストは `tempfile.mkdtemp()` の中に `db.open_private(dir / "private.db")`・`db.open_shared(dir / "shared.db")` で作ったファイルを使い、
  表には SQL の `INSERT` で直接、架空の行を入れて準備する（ほかのモジュールの関数は使わない）。日時は `"2026-10-01T09:00:00+00:00"` のような文字列でよい
- 次の例をテストで確かめる。準備：スレッド `t1` に発言 `m1`（u1）・`m2`（u2、`reply_to_id="m1"`）、スレッド `t2` に発言 `m3`（u1）。
  3つとも `texts` に本文あり。`reactions` に `("m1", "👍", "u2")`・`("m3", "👍", "u2")`。
  `readings` に1行（`reading_id=1`）、`labels` に `(1, "m1", "question", NULL, NULL, "r")` と `(1, "m2", "answer", NULL, "m1", "r")`。
  `segments` に `(1, 1, "calm")`、`segment_messages` に `(1, "m1")`・`(1, "m2")`、`topic_mentions` に `(1, "料理", "m1")`、`event_mentions` に `(1, "welcome", "m1")`
  - `delete_messages(private, shared, ["m1"])` →
    `messages` は `m2`・`m3` だけで、`m2` の `reply_to_id` は NULL。`texts` は `m2`・`m3` だけ。`reactions` は `("m3", "👍", "u2")` だけ。
    `labels` は `m2` の1行だけで、その `target_message_id` は NULL。`segment_messages` は `(1, "m2")` だけ。`topic_mentions`・`event_mentions` は空。
    `segments` と `readings` の行は残る
  - `delete_messages(private, shared, [])` → 何も変わらない
  - `delete_thread(private, shared, "t1")` → `threads` から `t1` の行が消え、`t2` は残る。`messages`・`texts` は `m3` だけ
  - `texts` にだけあって `messages` に無い発言（`thread_id="t1"`、`message_id="m9"`）も、`delete_thread(private, shared, "t1")` で消える
  - `_chunks(list(range(1200)), 500)` → 長さ 500・500・200 の3つのリスト
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
