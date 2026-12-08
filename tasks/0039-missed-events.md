---
id: 0039
title: 知らせで取りこぼした発言・スレッドを数え、知らせの文を作る（neplector/missed_events.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0066-count-events-the-bot-missed.md
- work/neplector/private_state.py
- work/neplector/changes.py
- work/neplector/db.py
protected_files:
- work/tests/test_missed_events.py
human_review: false
expected_outputs:
- work/neplector/missed_events.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_missed_events"
branch: task/0039-a1
attempt: 1
qwen_self_report: success
implementer_report: 'work/neplector/missed_events.py を新規作成した。find_missed と describe_missed
  を、指示の決まりと受け入れテスト work/tests/test_missed_events.py に合わせて実装した。import は標準ライブラリと .private_state
  の get_state・set_state のみ。テストファイルは変更していない。

  （仕組みの注記：4回目の生成で、自動テストに合格した。段: qwen）'
last_changed_files:
- work/neplector/missed_events.py
auto_check: pass
review_reason: work/neplector/missed_events.py の実装は指示の決まりと受け入れテストに合っている。確認は読み取りのみ（Bash
  が使えず、テストは実行していない）。テストを1件ずつ実装に当てはめ、20件すべての期待値と一致することを確かめた。対象の4条件（LATE・期間の SETTLE
  除外・読んでいたチャンネル・外していた人）、seq 順、1件1回の確かめ（each change is counted once）、describe の形式と
  MAX_PLACES の省略も一致する。db.py で listening_periods.ended_at は NOT NULL、時刻は UTC の ISO
  文字列と確認でき、fromisoformat の比較で例外になる箇所はない。import は標準ライブラリと .private_state の get_state・set_state
  だけ。テストファイルとほかのファイルの変更はなく、差分は新規ファイル1つ。残る指摘は nit のみ：typing.Any が未使用の import として残っている。
claude_review: pass
---
## Instructions

1回の処理（30分ごと）の取り込みのあとに、「知らせ（Discord がすぐ送ってくるもの）で記録できず、取り込みで遅れて記録された」発言とスレッドを数え、
運営者への知らせの文を作る部分を書く（ADR 0066 判断1・2 と、その追記）。
作るのは新しいファイル `work/neplector/missed_events.py` だけ。1回の処理につなぐのは Claude がする。

使う表（どれも `work/neplector/db.py` にある。表は変えない）：

- `shared` の `changes`（`seq`・`at`・`kind`・`message_id`・`thread_id`・`channel_id`・`user_id`）：変わったことを記録した順の一覧。`at` は記録した時刻
- `shared` の `messages`（`message_id`・`created_at`）と `threads`（`thread_id`・`created_at`）：作られた時刻
- `shared` の `listening_periods`（`started_at`・`ended_at`）：知らせを受けていた期間
- `shared` の `channels`（`channel_id`・`reading`）：`reading = 1` が今読んでいるチャンネル
- `private` の `state`：`private_state.get_state` / `set_state` で読み書きする

**受け入れのテスト `work/tests/test_missed_events.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 決まり

- import してよいのは標準ライブラリ（`json`・`sqlite3`・`collections`・`dataclasses`・`datetime`・`typing`）と、`.private_state`（`get_state`・`set_state`）だけ
- 時刻の文字列は `datetime.fromisoformat` で読んでから比べる（文字列のまま比べない。小数の秒があるものと無いものが混ざる）
- 発言の本文は読まない（`texts` の表に触れない）
- ファイルの先頭：

```python
"""知らせで取りこぼした発言・スレッドを数える（ADR 0066 判断1・2）。

1回の処理の取り込みのあとに、前の確認から増えた changes の message.create・thread.create を見る。
記録した時刻が、作られた時刻より LATE 以上遅く、作られた時刻が知らせを受けていた期間の中（始まりから SETTLE は除く）で、
前の確認のときに既に読んでいたチャンネルのもので、前の確認のときに外していた人のものではないものを「取りこぼした」と数える。
どこまで確かめたかは private.db の state に残し、1件は1回だけ数える。
"""

from __future__ import annotations
```

### 1. 定数とデータの形

```python
CHECKED_SEQ_KEY = "missed.checked_seq"   # どこまで確かめたか（changes の seq）
CHANNELS_KEY = "missed.channels"         # 前の確認のときに読んでいたチャンネル（JSON の文字列の一覧）
EXCLUDED_KEY = "missed.excluded"         # 前の確認のときに外していた人（JSON の文字列の一覧）
LATE = timedelta(minutes=2)
SETTLE = timedelta(minutes=1)
MAX_PLACES = 10
```

- `Missed`：`@dataclass(frozen=True)`。欄は順に `kind: str`（`"message.create"` か `"thread.create"`）、`channel_id: str`、`thread_id: str`、
  `message_id: str | None`（スレッドなら `None`）、`delay: timedelta`（記録した時刻 − 作られた時刻）

### 2. `find_missed(private, shared, excluded: Collection[str]) -> list[Missed]`

`excluded` は、今外している人の ID の集まり。

1. `last` ＝ `changes` の `seq` の最大（行が無ければ 0）。`reading` ＝ `channels` の `reading = 1` の `channel_id` を並べ替えた一覧
2. `get_state(private, CHECKED_SEQ_KEY)` が `None`（初めての確認）なら、手順6 の「覚える」だけをして、空の一覧を返す
3. 前の確認の値を読む：`CHANNELS_KEY` と `EXCLUDED_KEY` を `json.loads` した集まり（`None` なら空）
4. `changes` のうち、`seq` が「確かめたところ」より大きく `last` 以下で、`kind` が `message.create` か `thread.create` の行を、`seq` の順に見る。1行ずつ：
   - 作られた時刻：`message.create` なら `messages` のその `message_id` の `created_at`。`thread.create` なら `threads` のその `thread_id` の `created_at`。**行が無ければ飛ばす**
   - 次の4つにすべて当てはまれば、`Missed` を1つ足す（`message_id` は `message.create` のときだけ、その値。`thread.create` は `None`）
     1. `at` − 作られた時刻 が `LATE` 以上
     2. `listening_periods` のどれか1つで、`started_at + SETTLE` ≦ 作られた時刻 ≦ `ended_at`（両端を含む）
     3. `channel_id` が、手順3 の「前の確認のときに読んでいたチャンネル」に入っている
     4. `user_id` が `None`、または手順3 の「前の確認のときに外していた人」に入っていない
5. 4 で見た行は、当てはまっても当てはまらなくても、確かめ終わったとする
6. 覚える：`CHECKED_SEQ_KEY` に `str(last)`、`CHANNELS_KEY` に `json.dumps(reading)`、`EXCLUDED_KEY` に `json.dumps(sorted(excluded))` を書く
7. 足した `Missed` の一覧（`seq` の順）を返す

### 3. `describe_missed(missed: list[Missed]) -> tuple[str, str] | None`

運営者への知らせの (絵文字, 本文)。`missed` が空なら `None`。そうでなければ絵文字は `"⚠️"`、本文は次の形（1行。改行は入れない）：

```
知らせで取りこぼした記録がありました（1回の処理で、遅れて記録しました。ADR 0066）：発言 {発言の数}件・スレッド {スレッドの数}件。いちばん長い遅れ {分}分。場所：{場所1}、{場所2}、…
```

- 発言の数は `kind` が `message.create` の数、スレッドの数は `thread.create` の数
- 分は、`delay` のいちばん大きいものの秒数を 60 で割り、切り捨てた整数
- 場所は `(channel_id, thread_id)` ごとにまとめ、**一覧に初めて出てきた順**に並べる。1つの場所は
  `thread_id == channel_id` なら `チャンネル {channel_id}（{件数}件）`、そうでなければ `チャンネル {channel_id} のスレッド {thread_id}（{件数}件）`。件数はその場所の `Missed` の数
- 場所が `MAX_PLACES` より多ければ、初めの `MAX_PLACES` 個だけを書き、最後に `ほか {残りの数}か所` を足す（これも `、` でつなぐ）

例は、テストの `test_describe` を見る。

## Acceptance Criteria

- `work/tests/test_missed_events.py` がすべて通る
- 作ったファイルは `work/neplector/missed_events.py` だけ。テストと、ほかのファイルは変えていない
- import は標準ライブラリと、`.private_state` の `get_state`・`set_state` だけ
