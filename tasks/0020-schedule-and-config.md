---
id: '0020'
title: 時刻の仕事の判定（schedule.py を新しく作る）と、常駐のための設定の項目（config.py・cycle.py を直す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/config.py
- work/neplector/cycle.py
protected_files:
- work/tests/test_schedule.py
- work/tests/test_config.py
- work/tests/test_cycle.py
human_review: false
expected_outputs:
- work/neplector/schedule.py
- work/neplector/config.py
- work/neplector/cycle.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0020-a1
attempt: 1
qwen_self_report: success
implementer_report: schedule.py を新規作成し、config.py を全面書き直し（update_hours 削除、cycle_minute・recheck_hour・excluded_ids_file・voice_channel_ids
  追加、after_cycle→services への変更、Service に hours 追加）、cycle.py を2か所編集（after_cycle→services、コメント変更）。受け入れテスト3ファイルは変更していない。
last_changed_files:
- work/neplector/schedule.py
- work/neplector/config.py
- work/neplector/cycle.py
auto_check: pass
review_reason: 受け入れテスト（schedule・config・cycle）の期待値は、schedule.py と config.py を読んで1件ずつ照らし合わせて合うことを確かめた。update_hours・after_cycle
  の残りは、タスク範囲外の docs と tick.py のコメントだけ。ただし schedule.py の last_slot に欠陥がある。`allowed
  = set(hours)` の前に `list(hours)` で中身を一度読むので、Iterable として generator（例：`(h for h in
  [10, 22])`）を渡すと、中身が空になり、常に None を返す。仕様の型は Iterable[int] なので、1行で直せる（先に `set(hours)`
  を作り、その空判定をする）。直したうえで再判定が必要。
claude_review: needs_human
resolved_directly: Qwen の実装はテストに全部合格。レビューの指摘（hours を list() で一度読むので、generator を渡すと空になる）を
  Claude が1行直して取り込んだ
---
## Instructions

常駐の `neplector serve` のために、「今、どの仕事をする時刻か」の判定と、設定の項目を用意する（`docs/design/serve.md` の1、ADR 0015・0018）。
**受け入れのテスト `work/tests/test_schedule.py`・`test_config.py`・`test_cycle.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `schedule.py`（新しく作る）・`config.py`・`cycle.py` の3つだけ。標準ライブラリだけを使う。

### 1. `schedule.py`：2つの関数

先頭に説明文（「時刻の仕事の判定。毎時の1回の処理・1日1回の取り込み直し・サービスの時刻に使う。止まっていて時刻を過ぎていたら、1回だけ追いつく」の趣旨）。

```python
def last_slot(now: datetime, minute: int, tz: tzinfo, hours: Iterable[int] | None = None) -> datetime | None:
    """now 以前（now ちょうどを含む）で最も新しい「tz の時刻で、hours のどれかの時の minute 分 0 秒」。
    hours が None なら毎時。hours が空なら None。返す時刻は tz の時刻。"""

def is_due(now: datetime, last_run: datetime | None, minute: int, tz: tzinfo, hours: Iterable[int] | None = None) -> bool:
    """last_slot があり、かつ（last_run が None か、last_run < last_slot）なら True。"""
```

- `last_slot` の作り方の例：`now.astimezone(tz)` の分を `minute`、秒・マイクロ秒を 0 にする。それが `now` より後なら1時間戻す。
  そこから1時間ずつ戻り、時が `hours` に入っている最初のものを返す（`hours` が None なら最初のもの）。8日分（192回）戻っても無ければ None
- 時刻の比べ方は aware な datetime どうしの比較（時差が違っても、同じ瞬間なら等しい）

### 2. `config.py`：設定の項目を入れ替える

- **`update_hours` を消す**（`Config` の項目・`_KNOWN_KEYS`・`_check_update_hours` の関数と呼び出し）。もう使わない（ADR 0015）。書いてあれば「知らないキー」の誤りになる
- `Config` に足す（`update_hours` があった場所に `cycle_minute`・`recheck_hour`、`excluded_ids` の次に `excluded_ids_file`・`voice_channel_ids`）：
  - `cycle_minute: int = 40`（毎時の1回の処理の分。`_check_int` で 0〜59）
  - `recheck_hour: int = 4`（直近7日の取り込み直しをする時。`_check_int` で 0〜23）
  - `excluded_ids_file: str | None = None`（ID の一覧のファイル。ADR 0018 判断2。あるときは空でない文字列。違えば誤り（メッセージにキーの名前））
  - `voice_channel_ids: tuple[str, ...] = ()`（記録するボイスチャンネル。`_check_id_list` で読む）
  - `_KNOWN_KEYS` にも4つを足す
- **`after_cycle` を `services` にする**（`Config` の項目名・`_KNOWN_KEYS`・関数名 `_check_services`・すべての誤りのメッセージの `after_cycle` → `services`）
  - `Service` に `hours: tuple[int, ...]` を足す（`command` の次。既定なし）。説明文も「サービスごとに決めた時刻に動かすサービス（ADR 0013・0015）」にする
  - `[[services]]` の中で知っているキーは `name`・`command`・`hours`・`timeout_minutes`
  - `hours` は必須。空でない配列で、中身は 0〜23 の整数（真偽は数ではない）、重なりなし。小さい順に並べ直して tuple に。
    違えば `ConfigError`（メッセージに `services.hours` を含める）

### 3. `cycle.py`：名前の変更だけ

`config.after_cycle` を `config.services` にする。`ServiceFailure` の `name` のコメントの `after_cycle.name` も `services.name` にする。ほかは変えない
（サービスを1回の処理から切り離すのは、後のタスク）。

### 気をつけること

- テストの値を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
