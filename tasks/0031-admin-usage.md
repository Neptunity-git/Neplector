---
id: '0031'
title: 管理画面のための、API の記録の集計（admin_usage.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0054-admin-screen.md
protected_files:
- work/tests/test_admin_usage.py
human_review: false
expected_outputs:
- work/neplector/admin_usage.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_admin_usage"
qwen_self_report: success
auto_check: pass
claude_review: needs_human
retry_count: 0
branch: task/0031-a3
attempt: 3
implementer_report: '原因は実装の誤りだった。amount_of の /v1/texts 分岐が、先頭で texts を 0 に正規化してから判定していたため、texts
  キーが無い行（例 {path: /v1/texts?after=1, rows: 5}）で texts が 0 になり、(0, 0) を返してテストの期待値 (0,
  5) に合わなかった。仕様は「texts があって None でなければそれ、無ければ rows」なので、正規化後の値ではなく元の entry.get("texts")
  を見て None のときだけ rows を使うよう修正した。/v1/texts 分岐の判定行のみを置き換え、他は変えていない。

  （仕組みの注記：5回目の生成で、自動テストに合格した。段: qwen）'
last_changed_files:
- work/neplector/admin_usage.py
review_reason: テストの21件は仕様どおりに読めて通ると判断でき、他の関数（summarize・recent・amount_of）も仕様と一致していました。ただし
  read_jsonl は、仕様の「読めない行は飛ばす」を満たしていません。UTF-8 として壊れた行（途中で切れた多バイト文字など）が1つあると、open/読み込みの段階で
  UnicodeDecodeError が出て関数全体が落ちます。JSON として読めない行は飛ばす一方、文字化けの行は飛ばさず、管理画面が止まります。修正は、読み込みで
  errors="replace" を付けるか、UnicodeDecodeError を捕まえて飛ばすだけでよく、設計判断は要りません。テストも、この場合を検証していません。あわせて、recent
  は at が時差なし（naive）の行と時差あり（aware）の行が混ざると比較で TypeError になります。仕様は UTC 付きの文字列としているので、これは別件として確認を勧めます。
resolved_directly: Qwen の下書きを main に持ってきて、壊れた UTF-8 の行と時差の混在を Claude が直した（レビューが3回、別の穴を見つけたため）
---
## Instructions

管理画面（ADR 0054 判断3・4）に出す数字を、API の問い合わせの記録から出す。作るのは新しいファイル `work/neplector/admin_usage.py` だけ。
画面・待ち受けは Claude が別に作るので、ここでは数字を出す関数だけを書く。

**受け入れのテスト `work/tests/test_admin_usage.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 記録の形

`api-access.jsonl` は1行に1つの JSON の辞書。例：

```json
{"at": "2026-11-10T03:10:00+00:00", "prefix": "nep_abc", "user_id": "100", "path": "/v1/tables/members", "status": 200, "rows": 40, "texts": 0, "place": null, "bytes": 1000}
```

- `at`：時刻（ISO 形式の文字列。UTC）。`datetime.fromisoformat` で読む。読めない・無い行は、集計にも `recent` にも使わない
- `user_id`：人の ID（文字列）。キーが無い問い合わせでは `null`
- `status`：答えの番号。**200 のときだけ量を数える**
- `rows`・`texts`：行数・本文の件数。無いことも、`null` のこともある
- `bytes`：返した大きさ。**古い行には無い**

### 決まり

- 標準ライブラリだけを使う。`neplector` のほかのファイルは import しない
- ファイルの先頭：

```python
"""管理画面の集計（ADR 0054 判断3・4）。API の問い合わせの記録から、人ごと・時間ごと・日ごとの量を出す。中身（本文）は扱わない。"""

from __future__ import annotations
```

### 1. `read_jsonl(path: Path) -> list[dict]`

ファイルを1行ずつ JSON として読み、辞書の行だけを、ファイルの順に返す。読めない行・空の行・辞書でない行（`[1, 2]` など）は飛ばす。ファイルが無ければ `[]`。

### 2. `amount_of(entry: dict) -> tuple[int, int]`

1行が取った量を `(行数, 本文の件数)` で返す（今の `api_guard.py` の数え方と同じ）。

- `path` が `/v1/texts` で始まる：`(0, 本文の件数)`。本文の件数は `texts` があって `None` でなければそれ、無ければ `rows`
- それ以外：`(rows, texts)`
- 無い・`None` の数は 0

### 3. `Amount`（dataclass）

```python
@dataclass
class Amount:
    rows: int = 0
    texts: int = 0
    bytes: int | None = None   # bytes を持つ行が1つも無ければ None。あれば、持つ行の bytes の合計
    requests: int = 0          # 数えた行の数
```

### 4. `PersonUsage`（dataclass）

項目：`user_id: str`、`hour: Amount`、`today: Amount`、`days: list[tuple[date, Amount]]`、`last_used: datetime | None`、`failures_today: int`

### 5. `summarize(entries: list[dict], now: datetime, tz: tzinfo, days: int = 30) -> dict[str, PersonUsage]`

人の ID → その人の集計。時刻は、すべて `tz` に直してから比べる（日本の時刻なら、日の区切りは日本の 0時）。

- **入る人**：`user_id` があり、`at` が読める行を1つでも持つ人（いつの行でも、どの `status` でも）。行が無ければ `{}`
- `hour`：`now` と同じ「時」（同じ日付・同じ時）の、`status` 200 の行の合計
- `today`：`now` と同じ日付の、`status` 200 の行の合計
- `days`：今日を最後とする `days` 日ぶん（古い日が先）。それぞれ `(日付, その日の status 200 の行の合計)`。行の無い日は `Amount()`。最後の要素の量は `today` と同じ
- `last_used`：`status` 200 の行のうち、いちばん新しい時刻（`tz` に直した `datetime`）。無ければ `None`
- `failures_today`：今日の、`status` が 200 でない行の数

### 6. `recent(entries: list[dict], limit: int = 50) -> list[dict]`

`at` が読める行を、新しい順に最大 `limit` 個、受け取った辞書のまま返す（`user_id` が無い行も入れる）。時刻が同じなら、リストで後ろにある行を先に。
送った知らせ（`alerts.jsonl`。これも `at` を持つ）にも同じ関数を使う。
