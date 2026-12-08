---
id: '0025'
title: ロールの期間・在籍期間のビューを足す（db.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
protected_files:
- work/tests/test_period_views.py
human_review: false
expected_outputs:
- work/neplector/db.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0025-a1
attempt: 1
qwen_self_report: success
implementer_report: SHARED_SCHEMA の current_events ビューの前に、role_periods と membership_periods
  の2つのビューを追加した。指示の手がかりどおり、記録時刻に ROW_NUMBER/LEAD を付けた CTE と、n - ROW_NUMBER() OVER (PARTITION
  BY 組 ORDER BY n) の「かたまりの番号」で区間をまとめ、started_at は最小時刻、ended_at はかたまりの最大 n が全体の最大 n
  なら NULL、そうでなければかたまり内の次の記録時刻の最大とした。受け入れテスト work/tests/test_period_views.py は変更していない。
last_changed_files:
- work/neplector/db.py
auto_check: pass
review_reason: role_periods と membership_periods のビューが指示どおり CREATE VIEW IF NOT EXISTS
  で current_events の前に追加され、ウィンドウ関数による連続区間の方式も指示の手がかりどおり。受け入れテスト test_period_views.py
  の期待値（role は u1/r1 A→C、u2/r1 A→B と C→NULL、membership は u2 A→B と C→NULL など）を SQL で手で追って一致を確認した。テストは未変更で、db.py
  以外の変更はなし。Bash が使えず実行による再現はできていない（worker 報告の364件合格とは整合）。
claude_review: pass
---
## Instructions

`shared.db` のロールとメンバーの記録（`role_snapshots`・`membership_snapshots`）は、「変わったときに、その時点の全員分を残す」形で、
「発言したとき、その人がどのロールだったか」を出しにくい。「誰が・いつから・いつまで」の形に並べ直すビューを2つ足す（`docs/design/before-backfill.md` の4）。
**受け入れのテスト `work/tests/test_period_views.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `db.py` だけ。

### ビューの中身

`SHARED_SCHEMA` の `current_events` のビューの前に、`CREATE VIEW IF NOT EXISTS` で2つ足す。それぞれ、上に1〜2行の SQL のコメント（`-- `）で中身を書く。

| ビュー | 列 | 元の表 | 組 |
|---|---|---|---|
| `role_periods` | `user_id, role_id, started_at, ended_at` | `role_snapshots` | `(user_id, role_id)` |
| `membership_periods` | `user_id, started_at, ended_at` | `membership_snapshots` | `user_id` |

1つの「期間」＝ 同じ組が、続けて並んだ記録（記録の時刻 `recorded_at` を古い順に並べたもの）に出ているあいだ。

- `started_at`：その期間の最初の記録の時刻
- `ended_at`：その期間の最後の記録の、**次の記録の時刻**（その組が無くなった最初の記録）。期間が最後の記録まで続いていれば NULL
- 途中の記録で組が無くなり、後の記録でまた出てきたら、別の期間（別の行）にする

### 書き方の手がかり

SQLite のウィンドウ関数（`ROW_NUMBER()`・`LEAD()`。Python の SQLite で使える）を使う：

1. 記録の時刻の一覧（`SELECT DISTINCT recorded_at FROM 元の表`）に、古い順の番号 `n`（`ROW_NUMBER() OVER (ORDER BY recorded_at)`）と、
   次の記録の時刻（`LEAD(recorded_at) OVER (ORDER BY recorded_at)`）を付ける
2. 元の表の行に `n` を付け、`n - ROW_NUMBER() OVER (PARTITION BY 組 ORDER BY n)` を「かたまりの番号」にする（続いている記録は同じ番号になる）
3. 組とかたまりの番号でまとめ、`started_at` ＝ 最小の時刻、`ended_at` ＝ かたまりの最大の `n` が全体の最大の `n` なら NULL、そうでなければかたまりの中の「次の記録の時刻」の最大

### 気をつけること

- テストの ID・時刻を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の SQLite の両方）
