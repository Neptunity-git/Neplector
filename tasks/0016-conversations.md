---
id: '0016'
title: まだ読んでいない発言を、会話のまとまりに分け、落ち着いたものを選ぶ（conversations.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/models.py
- docs/decisions/0015-mission-and-reading-timing.md
protected_files:
- work/tests/test_conversations.py
human_review: false
expected_outputs:
- work/neplector/conversations.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0016-a1
attempt: 1
qwen_self_report: success
implementer_report: work/neplector/conversations.py に pick_conversations を実装した。受け入れテスト
  work/tests/test_conversations.py は変更していない。
last_changed_files:
- work/neplector/conversations.py
auto_check: pass
review_reason: work/neplector/conversations.py の pick_conversations は指示どおり。古い順に並べ直し、2時間・24時間・100件の3条件で区切り、最後のまとまりだけ
  now 基準で3条件を判定して選んでいる。受け入れテスト6本を一つずつ手で追い、区切り位置・境界値（ちょうど2時間・24時間・100件）・設定変更・入力順を含めて期待値と一致することを確認した。テストは変更されておらず（diff
  は新規ファイル1つだけ）、標準ライブラリ（datetime）のみを使用している。
claude_review: pass
---
## Instructions

AI の読み取りを「会話が落ち着いたら読む」形にする（ADR 0015 判断2）。その最初の部品として、1つのスレッドのまだ読んでいない発言を、
会話のまとまりに分け、読んでよい（落ち着いた）まとまりだけを返す関数を、新しいファイル `work/neplector/conversations.py` に書く。
**受け入れのテスト `work/tests/test_conversations.py` は Claude が書いてある。このテストは変えない**（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。
**ほかのファイルは変更しない**。標準ライブラリだけを使う。

ファイルの先頭の説明文：`"""会話が落ち着いたら読む（ADR 0015 判断2）：まだ読んでいない発言を会話のまとまりに分け、読んでよいものを選ぶ。"""`

### `pick_conversations(messages, now, gap=timedelta(hours=2), span=timedelta(hours=24), max_messages=100) -> list[tuple[Message, ...]]`

- `messages`：1つのスレッドのまだ読んでいない発言（`models.Message`。`created_at` は UTC の datetime）。並び順は決まっていないので、最初に `created_at` の古い順に並べ直す
- `now`：今の時刻（UTC の datetime）

**分け方**：古い順に1つずつ見て、今のまとまりが空でなく、次のどれかに当てはまったら、その発言から新しいまとまりを始める：

1. その発言の時刻 − 今のまとまりの最後の発言の時刻 ≥ `gap`
2. その発言の時刻 − 今のまとまりの最初の発言の時刻 ≥ `span`
3. 今のまとまりの発言の数 ≥ `max_messages`

**選び方**：最後のまとまり以外は、すべて読んでよい（後ろに次のまとまりがあるので、もう終わっている）。最後のまとまりは、次のどれかに当てはまれば読んでよい：

1. `now` − 最後の発言の時刻 ≥ `gap`（落ち着いた）
2. `now` − 最初の発言の時刻 ≥ `span`（途切れない会話）
3. 発言の数 ≥ `max_messages`

読んでよいまとまりを、古い順に、発言のタプルの一覧で返す。発言が無ければ空の一覧。

### 気をつけること

- テストの ID・時刻を作り替えない。テストを読んで、期待している値をそのまま確かめる（ちょうど2時間・ちょうど24時間・ちょうど100件は「当てはまる」）
