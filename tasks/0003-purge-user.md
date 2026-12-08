---
id: '0003'
title: 外れた人・削除されたアカウントの記録を、2つのファイルから消す（purge.py に purge_user を足す）
status: done
depends_on:
- '0002'
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- work/neplector/purge.py
- docs/design/data-model.md
- docs/decisions/0011-optout-details.md
human_review: false
expected_outputs:
- work/tests/test_purge_user.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 0
branch: task/0003-a1
attempt: 1
implementer_report: purge_user を work/neplector/purge.py の末尾に追加し、テストを work/tests/test_purge_user.py
  に作成した。既存関数は変更していない。
last_changed_files:
- work/tests/test_purge_user.py
- work/neplector/purge.py
review_reason: purge_user は指示どおり delete_messages に発言削除を任せ、reactions・labels・members・membership_snapshots・daily_stats・threads
  を指定の列で処理しています。既存関数と指定外のファイルは変更されていません。テストは指示の準備と期待値をそのまま再現し、全表の全行に "u2" が残らないことも確認しています。発言の無い人・2回呼び出しのテストもあります。ただし
  Bash が使えずテストは再実行していません（実装担当の報告では 187 件合格）。
---
## Instructions

外れた人（本人のコマンド・運営者の設定）と、Discord で削除されたアカウントの記録を消す関数 `purge_user` を、
既存の `work/neplector/purge.py` の最後に足す（edits で足してよい。既存の関数は変えない）。テストは新しいファイル `work/tests/test_purge_user.py` に書く。
**ほかのファイルは変更しない**。標準ライブラリだけを使う。

### `purge_user(private, shared, user_id: str) -> None`

ADR 0011 のとおり、その人の発言は台帳から完全に消す（件数も残さない）。

1. 消す発言を決める：shared の `messages` で `author_id` がその人の発言の ID（`SELECT message_id FROM messages WHERE author_id = ?`）
2. その発言を、既存の `delete_messages(private, shared, ids)` で消す（本文・台帳・リアクション・印・まとまりの所属・話題・出来事。返信先と印の対象の発言は NULL になる）
3. そのあと、`with shared:` の中で：
   - `reactions`：`user_id` がその人の行を消す（ほかの人の発言に付けたリアクション）
   - `labels`：`target_user_id` がその人の行は、`target_user_id` を NULL にする（ほかの人がその人に感謝した、などの印は残し、対象だけ消す）
   - `members`・`membership_snapshots`・`daily_stats`：`user_id` がその人の行を消す
   - `threads`：`owner_id` がその人の行は、`owner_id` と `title` を NULL にする（スレッドの行と、その中のほかの人の発言は残す）

発言が1つも無い人でも、3 は行う。

## Acceptance Criteria

- `work/neplector/purge.py` に `purge_user(private, shared, user_id)` があり、既存の `delete_messages`・`delete_thread`・`_chunks` は変わっていない
- テストは `tempfile.mkdtemp()` の中に `db.open_private(dir / "private.db")`・`db.open_shared(dir / "shared.db")` で作ったファイルを使い、
  表には SQL の `INSERT` で直接、架空の行を入れて準備する。日時は `"2026-10-01T09:00:00+00:00"` のような文字列でよい
- 次の例をテストで確かめる。準備：
  - `threads` に `("t1", "c1", "u2", "2026-10-01T09:00:00+00:00", "u2の相談", "[]")` と `("t2", "c1", "u1", "2026-10-01T09:00:00+00:00", "雑談", "[]")`
  - `messages`：`m1`（t1、u2）、`m2`（t1、u1、`reply_to_id="m1"`）、`m3`（t2、u1）。3つとも `texts` に本文あり
  - `reactions`：`("m1", "👍", "u1")`・`("m3", "🎉", "u2")`・`("m3", "👍", "u3")`
  - `readings` に1行（`reading_id=1`）、`labels`：`(1, "m1", "question", NULL, NULL, "r")`・`(1, "m2", "answer", NULL, "m1", "r")`・`(1, "m3", "gratitude", "u2", NULL, "r")`
  - `members`：u1・u2、`membership_snapshots`：`("2026-10-01T00:00:00+00:00", "u1")`・`("2026-10-01T00:00:00+00:00", "u2")`、
    `daily_stats`：`("2026-10-01", "u1")`・`("2026-10-01", "u2")`（ほかの列は既定値）
- `purge_user(private, shared, "u2")` のあと：
  - `messages` は `m2`・`m3` だけ。`m2` の `reply_to_id` は NULL。`texts` は `m2`・`m3` だけ
  - `reactions` は `("m3", "👍", "u3")` だけ
  - `labels` は `m2`（`target_message_id` は NULL）と `m3`（`target_user_id` は NULL）の2行
  - `members`・`membership_snapshots`・`daily_stats` は u1 の行だけ
  - `threads` の t1 は `owner_id` と `title` が NULL（行は残る）。t2 は変わらない
  - どの表の、どの列にも `"u2"` という値が残っていない（shared.db の全部の表の全部の行を読んで確かめる）
- 発言の無い人（`"u9"`）で呼んでも、例外にならず、何も変わらない
- 同じ人で2回呼んでも、例外にならない
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
