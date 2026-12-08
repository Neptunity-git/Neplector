---
id: '0004'
title: 除外の一覧・取り込みの進み具合・状態の読み書きと、本文の期限切れの削除（private_state.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- docs/decisions/0011-optout-details.md
human_review: false
expected_outputs:
- work/neplector/private_state.py
- work/tests/test_private_state.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: failure
auto_check: fail
claude_review: n/a
retry_count: 2
branch: task/0004-a2
attempt: 2
implementer_report: 'edits の 1 番目（work/tests/test_private_state.py）：同じファイルを files
  と edits の両方に入れています。どちらか一方にすること。何も書き込んでいません（書き直させても直りませんでした。1回目の問題: edits の 1 番目（work/tests/test_private_state.py）：同じファイルを
  files と edits の両方に入れています。どちらか一方にすること）'
last_changed_files:
- work/neplector/private_state.py
- work/tests/test_private_state.py
resolved_directly: Qwen の1回目（task/0004-a1）の実装を main に取り込み、テストの期待値の誤り（365日の段階を飛ばしていた）と説明文を直した。2回目は
  files と edits の重複で何も書かれなかった
---
## Instructions

private.db の、除外の一覧（`excluded`）・取り込みの進み具合（`cursors`）・状態（`state`）を読み書きする関数と、
1年より古い本文を消す関数を、新しいファイル `work/neplector/private_state.py` に書き、テストを `work/tests/test_private_state.py` に書く。
**ほかのファイルは変更しない**。標準ライブラリだけを使う。表の形は `work/neplector/db.py` の `PRIVATE_SCHEMA` を見る。

ファイルの先頭の説明文：`"""private.db の内部の記録：除外の一覧・取り込みの進み具合・状態。本文の保存の期限（ADR 0005）。"""`

`private` は `sqlite3.Connection`（`db.open_private` で開いたもの）。書き込みは関数ごとに `with private:` の中で行う。
日時は `value.astimezone(timezone.utc).isoformat()` で書く（例：`datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)` → `"2026-10-01T09:00:00+00:00"`）。

### 1. 除外の一覧

```python
def add_excluded(private, user_id: str, source: str, now: datetime) -> bool
def remove_excluded(private, user_id: str) -> bool
def excluded_ids(private) -> set[str]
```

- `add_excluded`：`source` は `"command"`（本人のコマンド）・`"config"`（運営者の設定）・`"deleted_account"`（削除されたアカウント）のどれか。それ以外は `ValueError`。
  まだ一覧に無ければ `(user_id, source, now)` を書いて True。すでにあれば何も変えずに False（最初に外れた理由と日時を残す）
- `remove_excluded`：本人のコマンドで戻るときに使う。`source` が `"command"` の行だけを消して True。
  行が無い、または `source` が `"command"` 以外（運営者が外した人・削除されたアカウントは、コマンドでは戻れない）なら、何も変えずに False
- `excluded_ids`：一覧の user_id の集まり

### 2. 取り込みの進み具合

```python
def get_cursor(private, channel_id: str) -> str | None
def set_cursor(private, channel_id: str, last_message_id: str, now: datetime) -> None
```

- `get_cursor`：そのチャンネルの `last_message_id`。無ければ None
- `set_cursor`：`(channel_id, last_message_id, now)` を書く。すでにあれば `last_message_id` と `updated_at` を上書きする

### 3. 状態

```python
def get_state(private, key: str) -> str | None
def set_state(private, key: str, value: str) -> None
```

- `get_state`：無ければ None。`set_state`：すでにあれば上書きする

### 4. 本文の期限

```python
def expire_texts(private, now: datetime, days: int = 365) -> int
```

- `texts` のうち、`created_at` が「`now` から `days` 日前」より前（小なり）の行を消し、消した行の数を返す
- 比べるときは、境目を `(now - timedelta(days=days)).astimezone(timezone.utc).isoformat()` の文字列にして、SQL の `created_at < ?` で比べる
- `days` が 1 より小さければ `ValueError`

## Acceptance Criteria

- `work/neplector/private_state.py` に上の9つの関数があり、名前と引数が上のとおり
- テストは `tempfile.mkdtemp()` の中に `db.open_private(dir / "private.db")` で作ったファイルを使う（`:memory:` は使わない）
- 次の例をテストで確かめる（`now = datetime(2026, 10, 29, 1, 0, tzinfo=timezone.utc)`）：
  - `add_excluded(p, "u1", "command", now)` → True。もう一度 `add_excluded(p, "u1", "config", now)` → False で、`excluded` の行は `("u1", "command", "2026-10-29T01:00:00+00:00")` のまま
  - `add_excluded(p, "u1", "other", now)` → `ValueError`
  - `remove_excluded(p, "u1")` → True、`excluded_ids(p)` → `set()`。もう一度 `remove_excluded(p, "u1")` → False
  - `add_excluded(p, "u2", "config", now)` のあと `remove_excluded(p, "u2")` → False で、`excluded_ids(p)` → `{"u2"}`。`"deleted_account"` でも同じ
  - `get_cursor(p, "c1")` → None。`set_cursor(p, "c1", "100", now)` のあと `set_cursor(p, "c1", "200", now)` → `get_cursor(p, "c1")` は `"200"`、`cursors` は1行
  - `get_state(p, "k")` → None。`set_state(p, "k", "a")`、`set_state(p, "k", "b")` → `get_state(p, "k")` は `"b"`
  - `texts` に SQL の `INSERT` で3行入れる：`created_at` が `"2025-10-28T00:00:00+00:00"`（`old`）・`"2025-10-29T01:00:00+00:00"`（`edge`、ちょうど365日前）・`"2026-10-01T00:00:00+00:00"`（`new`）。
    （`thread_id` は `"t1"`、`content` は架空の文）→ `expire_texts(p, now)` は 1 を返し、`old` だけが消える（`edge` はちょうど境目なので残る）
  - `expire_texts(p, now, days=30)` → `edge` が消える（`new` は 28日前なので残る）。`expire_texts(p, now, days=0)` → `ValueError`
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
