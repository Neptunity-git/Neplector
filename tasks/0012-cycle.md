---
id: '0012'
title: 1回の処理をつなぐ：除外の反映・取り込み・区切りの読み取り・話題の整理・集計・本文の期限・処理の記録・後に続くコマンド（cycle.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/config.py
- work/neplector/private_state.py
- work/neplector/tick.py
- work/neplector/window_reader.py
- docs/design/overview.md
protected_files:
- work/tests/test_cycle.py
human_review: false
expected_outputs:
- work/neplector/cycle.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 1
branch: task/0012-a2
attempt: 2
implementer_report: '前回の失敗はすべて実装の誤り（_known_topics の SQL）が原因と判断した。テストの期待値は仕様どおりで、変えていない。


  切り分け:

  - test_one_cycle / test_second_cycle / test_unreadable_replies / test_failed_commands
  が status=''error'' になるのは、_known_topics が `topic_mentions t` の `t.name` を読んで `no
  such column`（OperationalError）を投げていたため。指示の「1回目の試行の誤り」の通り。current_topics ビューの列は message_id,
  segment_id, raw_name, name なので、`SELECT name FROM current_topics GROUP BY name ORDER
  BY COUNT(DISTINCT message_id) DESC, name LIMIT 40` に直した。

  - test_known_topics_are_passed_to_the_reading の IndexError は、上記の例外で read_window
  が呼ばれず read_prompts が空だったのが原因。SQL を直せば read_window が呼ばれ、current_topics（topic_mentions
  に name 列はないが、ビュー経由なら name が読める）から「映画、大学」が得られ、read_window のプロンプトに「すでにある話題：映画、大学。」が入る。

  - test_failed_commands が ''error'' だったのも同じ例外が原因。SQL 修正で status=''ok'' になり、after_cycle_failures=((''echo'',''a''),)
  が得られる。


  受け入れテスト work/tests/test_cycle.py は変更していない。新しいテストも書かない（受け入れテストが仕様を網羅しているため）。'
last_changed_files:
- work/neplector/cycle.py
review_reason: cycle.py が指示の CycleResult と run_cycle の名前・形・手順どおりに実装されている。読んだ範囲では範囲外の変更は無い。受け入れテスト
  test_cycle.py は変更されておらず、読むと各テストが仕様（除外の反映と purge の順、区切りの進め方、すでにある話題の SQL と多い順、error
  時のコマンド不実行と runs の更新、コマンド失敗の継続、読めない返事でも区切りを進めること）を実際に検証している。read_window の WindowResult
  の transcripts/failed、Usage.calls と cost_usd(model) も llm.py・window_reader.py の定義と一致する。ただし、このレビューでは
  Bash が使えず、テストの再実行はしていない。合格の根拠は実装担当の報告（244 件 OK）と、コードとテストの読み合わせによる。
---
## Instructions

1回の処理（`docs/design/overview.md` の「3. 1回の処理（サイクル）」）を順につなぐ関数を、新しいファイル `work/neplector/cycle.py` に書く。
**受け入れのテスト `work/tests/test_cycle.py` は Claude が書いてある。このテストは変えない**（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。
**ほかのファイルは変更しない**。標準ライブラリだけを使う。Discord と AI には触れない（取り込み・AI・コマンドは、引数の関数を呼ぶだけ）。

ファイルの先頭の説明文：`"""1回の処理（サイクル）：除外の反映 → 取り込み → 区切りの読み取り → 話題の名前の整理 → 日ごとの集計 → 本文の期限 → 処理の記録 → 後に続くコマンド（docs/design/overview.md の3）。"""`

使ってよい import：
`from .daily_stats import rebuild_daily_stats`（`rebuild_daily_stats(shared, tz)`）、
`from .private_state import add_excluded, excluded_ids, expire_texts, get_state, set_state`、
`from .purge import purge_user`（`purge_user(private, shared, user_id)`）、
`from .tick import window_ends_between, window_start`、
`from .topic_step import refresh_topic_names`（`refresh_topic_names(private, shared, llm) -> bool`）、
`from .window_reader import read_window`。

### 1. `CycleResult`（`@dataclass(frozen=True)`）

```python
@dataclass(frozen=True)
class CycleResult:
    run_id: int
    status: str                      # "ok" か "error"
    error: str | None                # "error" のとき、f"{type(e).__name__}: {e}"
    windows: tuple[datetime, ...]    # 読んだ区切りの終わり（UTC。古い順）
    transcripts: int                 # read_window の transcripts の合計
    failed: int                      # read_window の failed の合計
    topics_refreshed: bool           # refresh_topic_names の返り値
    after_cycle_failures: tuple[tuple[str, ...], ...]   # 終了コードが 0 でなかった、後に続くコマンド
```

### 2. `run_cycle(private, shared, config, now, fetch, read_llm, names_llm, run_command, usages=()) -> CycleResult`

- `config` は `config.Config`、`now` はタイムゾーン付きの datetime、
  `fetch(private, shared, excluded)` は取り込みの関数、`read_llm`・`names_llm` は「依頼文 → 返事」の関数、
  `run_command(command: list[str])` は `returncode` を持つものを返す関数（本番は `subprocess.run`）、
  `usages` は `(llm.Usage, モデル名)` の並び（AI の使用量。処理の記録に書く）
- 日時は `now.astimezone(timezone.utc).isoformat()` の形で書く

手順：

1. `shared` の `runs` に `(started_at=now, status="running")` を1行書き、その `run_id`（`lastrowid`）を使う（`with shared:` の中で）
2. ここから 7 までを `try` の中で行う：
   1. `config.excluded_ids` の1人ずつ `add_excluded(private, user_id, "config", now)`。`excluded = excluded_ids(private)`
   2. `fetch(private, shared, excluded)`
   3. `excluded` の1人ずつ（`sorted` の順）`purge_user(private, shared, user_id)`
   4. 前に読んだ区切り：`get_state(private, "last_window_end")`（ISO の文字列。無ければ None）。
      `window_ends_between(前の区切り（datetime か None）, now, config.update_hours, config.tz)` の区切りの終わりごとに、古い順に：
      - すでにある話題：`shared` のビュー `current_topics` で、`name` ごとの `COUNT(DISTINCT message_id)` の多い順（同じなら `name` の順）に、最大40件の名前のタプル。
        SQL はこのとおりに使う：`SELECT name FROM current_topics GROUP BY name ORDER BY COUNT(DISTINCT message_id) DESC, name LIMIT 40`
        （`current_topics` の列は `message_id, segment_id, raw_name, name`。`topic_mentions` の表には `name` の列は無い。
        1回目の試行の誤り：`topic_mentions` の `t.name` を読んで `no such column` になった）
      - `read_window(private, shared, window_start(終わり, config.update_hours, config.tz), 終わり, read_llm, config.read_model, now, excluded, すでにある話題)`
      - その `transcripts`・`failed` を足し、`set_state(private, "last_window_end", 終わり（UTC）の isoformat())`（返事を読めなかった区切りも、先へ進める）
   5. `topics_refreshed = refresh_topic_names(private, shared, names_llm)`
   6. `rebuild_daily_stats(shared, config.tz)`
   7. `expire_texts(private, now, config.text_days)`
3. `try` の中で例外が出たら：`runs` のその行を `finished_at=now`・`status="error"`・`windows_read=それまでに読んだ区切りの数` にして、
   `CycleResult(run_id, "error", f"{type(e).__name__}: {e}", 読んだ区切り, …, after_cycle_failures=())` を返す（後に続くコマンドは動かさない。例外は外に出さない）
4. うまくいったら、`runs` のその行を `finished_at=now`・`status="ok"`・`windows_read=読んだ区切りの数`・
   `ai_calls=usages の calls の合計`・`cost_usd=usages の cost_usd(モデル名) の合計` にする。
   `usages` が空、または `cost_usd` が None のものが1つでもあれば、`cost_usd` は NULL
5. `config.after_cycle` のコマンドを順に、`run_command(list(コマンド))` で動かす。1つが失敗（`returncode != 0`）しても、残りは動かす。
   失敗したコマンドを `after_cycle_failures` に入れる
6. `CycleResult(run_id, "ok", None, …)` を返す

## Acceptance Criteria

- `work/neplector/cycle.py` に `CycleResult` と `run_cycle` があり、名前と形が上のとおり
- Claude が書いた `work/tests/test_cycle.py` が、変えないまま全部合格する
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
