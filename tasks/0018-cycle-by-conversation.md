---
id: 0018
title: 1回の処理を「会話が落ち着いたら読む」に切り替える（cycle.py・config.py・db.py・cli.py を直す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/cycle.py
- work/neplector/config.py
- work/neplector/db.py
- work/neplector/cli.py
- work/neplector/conversation_reader.py
protected_files:
- work/tests/test_cycle.py
- work/tests/test_config.py
- work/tests/test_cli.py
- work/tests/test_db.py
human_review: false
expected_outputs:
- work/neplector/cycle.py
- work/neplector/config.py
- work/neplector/db.py
- work/neplector/cli.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0018-a1
attempt: 1
qwen_self_report: success
implementer_report: ADR 0015 判断2 による読み取りの切り替えを実装した。config.py に会話の区切り3項目（settle_hours・max_span_hours・max_messages）を追加し、db.py
  の runs 列を conversations_read に変更（旧ファイルの列名変更も対応）、cycle.py を read_conversations 使用に書き換え（CycleResult
  を conversations/read_through 形式に）、cli.py のログ文も更新した。window_reader.py・tick.py は削除していない。受け入れテスト4ファイルは変更していない。
last_changed_files:
- work/neplector/cycle.py
- work/neplector/config.py
- work/neplector/db.py
- work/neplector/cli.py
auto_check: pass
review_reason: config.py・db.py・cycle.py・cli.py の変更は、タスク 0018 の指示（項目の追加、列名変更と旧ファイルの移行、read_conversations
  への切り替え、CycleResult の形、meta の read_through の書き込み、ログ文）と一致している。test_config・test_db・test_cycle・test_cli
  の期待値（時刻、列の並び、error 時の None など）とも矛盾しない。差分は指示の4ファイルに限られ、受け入れテストは変更されていない。ただし Bash
  が使えず実行による確認はできていないため、テスト結果は実装担当の報告（280 件合格）に基づく。
claude_review: pass
---
## Instructions

1回の処理（`run_cycle`）の読み取りを、12時間の区切りごと（`read_window`）から、会話が落ち着いたら読む形（`conversation_reader.read_conversations`）に切り替える（ADR 0015 判断2）。
**受け入れのテスト `work/tests/test_cycle.py`・`test_config.py`・`test_cli.py`・`test_db.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `cycle.py`・`config.py`・`db.py`・`cli.py` の4つだけ。
`window_reader.py`・`tick.py` は消さない（Claude が後で片付ける）。標準ライブラリだけを使う。

### 1. `config.py`：会話の区切りの設定を3つ足す

- `Config` に、`text_days` の次に3つの項目を足す：`settle_hours: int = 2`、`max_span_hours: int = 24`、`max_messages: int = 100`
- `_KNOWN_KEYS` に `"settle_hours"`・`"max_span_hours"`・`"max_messages"` を足す
- `load_config` で、`text_days` の次に `_check_int` で読む：`settle_hours`（1〜24、既定 2）、`max_span_hours`（1〜168、既定 24）、`max_messages`（10〜1000、既定 100）。
  `Config(...)` にも渡す

### 2. `db.py`：`runs` の列の名前を変える

- `SHARED_SCHEMA` の `runs` の `windows_read INTEGER NOT NULL DEFAULT 0,` を `conversations_read INTEGER NOT NULL DEFAULT 0,` にする（列の順は同じ）
- `open_shared` の、古いファイルを直す部分（`daily_stats` の `question` を見ているところ）の中、`try:` の中に、次を足す：

```python
            if "windows_read" in [row[1] for row in old.execute("PRAGMA table_info(runs)")]:
                with old:
                    old.execute("ALTER TABLE runs RENAME COLUMN windows_read TO conversations_read")
```

### 3. `cycle.py`：読み取りを切り替える

- import：`tick` と `window_reader` の import を消し、`from .conversation_reader import read_conversations` と `from datetime import timedelta` を使う。
  `private_state` からは `add_excluded, excluded_ids, expire_texts` だけを使う（`get_state`・`set_state` は使わなくなる）
- 先頭の説明文の「区切りの読み取り」を「会話の読み取り（会話が落ち着いたら読む。ADR 0015）」にする
- `CycleResult` を次の形にする（`windows` を消し、`conversations` と `read_through` を足す）：

```python
@dataclass(frozen=True)
class CycleResult:
    run_id: int
    status: str                      # "ok" か "error"
    error: str | None                # "error" のとき、f"{type(e).__name__}: {e}"
    conversations: int               # read_conversations の conversations
    transcripts: int                 # read_conversations の transcripts
    failed: int                      # read_conversations の failed
    topics_refreshed: bool           # refresh_topic_names の返り値
    service_failures: tuple[ServiceFailure, ...]   # 失敗したサービス（ADR 0013 判断3）
    read_through: datetime | None    # この時刻より前の会話は、全部読み終わった（"error" のときは None）
```

- `run_cycle` の、区切りの読み取りのところ（`last_end = get_state(...)` から、区切りの `for` の終わりまで）を、次に置き換える：

```python
        result = read_conversations(
            private, shared, read_llm, config.read_model, now, excluded, _known_topics(shared),
            gap=timedelta(hours=config.settle_hours), span=timedelta(hours=config.max_span_hours),
            max_messages=config.max_messages,
        )
        conversations, transcripts, failed = result.conversations, result.transcripts, result.failed
        read_through = result.oldest_unread or now
```

  （`try` の前で `conversations = 0` にしておく。`windows` の変数は消す）
- `runs` の `UPDATE` の `windows_read` を `conversations_read` にし、値は `conversations` にする（ok のときも error のときも）
- ok のとき、`runs` を更新する `with shared:` の中で、`meta` に「何時まで読み終わったか」を書く：
  `shared.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('read_through', ?)", (read_through.astimezone(timezone.utc).isoformat(),))`
- 返す `CycleResult`：ok のときは `read_through`、error のときは `None`。ほかの手順（除外・取り込み・話題の整理・集計・本文の期限・サービス）は今のまま

### 4. `cli.py`：ログの1行

`summarize` の ok のときの文を、次にする（ほかは変えない）：
`text = f"処理が終わりました（読んだ会話 {result.conversations}・読めなかったもの {result.failed}・費用 {cost}）"`

### 気をつけること

- テストの ID・時刻・返事を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
