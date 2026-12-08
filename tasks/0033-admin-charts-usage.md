---
id: "0033"
title: 管理画面のグラフの集計（今日の時間ごと・日付×時刻）を admin_usage.py に足す
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0056-admin-screen-tabs-and-charts.md
- work/neplector/admin_usage.py
protected_files:
- work/tests/test_admin_charts.py
human_review: false
expected_outputs:
- work/neplector/admin_usage.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_admin_charts tests.test_admin_usage"
qwen_self_report: n/a
auto_check: n/a
claude_review: n/a
retry_count: 0
resolved_directly: GPU の空きが 9.6GB で Qwen（12GB 要る）が動けなかったので、発案者の指示で Claude が main に直接書いた（コミット 2ee16f4。受け入れのテストは Windows・Linux で通る）
---
## Instructions

管理画面のグラフ（ADR 0056 判断1）に使う数字を出す関数を2つ、**今ある `work/neplector/admin_usage.py` の終わりに足す**。
今ある関数・クラス（`read_jsonl`・`amount_of`・`Amount`・`PersonUsage`・`_parse_at`・`_add_amount`・`summarize`・`recent`）は**変えない**。
足す2つは、今ある `_parse_at`（時刻を読む。時差の無い時刻は UTC とみなす。読めなければ None）と `_add_amount`（1行の量を Amount に足す）を使って書く。

**受け入れのテスト `work/tests/test_admin_charts.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 記録の形

`entries` は `read_jsonl` で読んだ、API の問い合わせの記録の行（辞書）のリスト。例：

```json
{"at": "2026-11-10T03:10:00+00:00", "user_id": "100", "path": "/v1/tables/members", "status": 200, "rows": 40, "texts": 0, "bytes": 1000}
```

時刻は、すべて `tz` に直してから日付と「時」を決める（日本の時刻なら、日の区切りは日本の 0時）。

### 1. `hourly_today(entries: list[dict], now: datetime, tz: tzinfo) -> dict[str, list[Amount]]`

人の ID → 今日（`now` を `tz` に直した日付）の 0時〜23時の、**24個の `Amount`** のリスト。

- 数えるのは、`user_id` があり、`status` が 200 で、時刻が読めて、`tz` での日付が今日の行だけ。その行の量を、`tz` での「時」の番号の `Amount` に `_add_amount` で足す
- 今日、数える行が1つも無い人は入れない。そういう人しかいなければ `{}`
- 24個の `Amount` は、それぞれ別のもの（`[Amount()] * 24` のように同じものを24回並べない。`[Amount() for _ in range(24)]` にする）

### 2. `heatmap(entries: list[dict], now: datetime, tz: tzinfo, days: int = 30) -> list[tuple[date, list[int]]]`

日付×時刻の、問い合わせの数。

- 今日を最後とする `days` 日ぶんを、**古い日が先**に並べる。それぞれ `(日付, 0時〜23時の24個の数)`。行の無い日は 24個の 0
- 数えるのは、時刻が読める行**すべて**（`status` も `user_id` も問わない。断られた問い合わせ・キーの無い問い合わせも数える）。1行で1つ数える
- その範囲の外の日付の行（`days` 日より前・明日以降）は数えない

## Acceptance Criteria

- `test_command` が通る（新しいテスト `test_admin_charts` と、今あるテスト `test_admin_usage` の両方）
- 変えたファイルは `work/neplector/admin_usage.py` だけ。標準ライブラリのほかに import を足さない
