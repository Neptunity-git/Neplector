---
id: '0011'
title: 話題の名前の整理を1つの手順にする：新しい名前があるときだけ AI にまとめさせ、名前の表を作り直す（topic_step.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/topics.py
- work/neplector/db.py
- work/neplector/reading_store.py
- docs/decisions/0006-topic-names.md
protected_files:
- work/tests/test_topic_step.py
human_review: false
expected_outputs:
- work/neplector/topic_step.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 0
branch: task/0011-a1
attempt: 1
implementer_report: work/neplector/topic_step.py を作成した。refresh_topic_names は、別名の表（state
  の topic_aliases）を読み、current_topics から (canonical(raw_name), message_id) の重なりを除いて名前ごとに件数を数え、unchecked_names
  が空でなく件数が2つ以上なら consolidate で AI を呼び、新しい別名の表を state に書き、件数を数え直して topic_checked を置き換え、最後に
  save_topic_names で名前の表を作り直す。AI を呼ばない場合は topic_checked と別名の表を変えず False を返す。受け入れテスト
  work/tests/test_topic_step.py は変更していない。
last_changed_files:
- work/neplector/topic_step.py
review_reason: work/neplector/topic_step.py の refresh_topic_names は指示の1〜6にそのまま対応している。AI
  を呼ぶ条件は unchecked_names が空でなく件数が2つ以上のときだけで、呼んだ後は別名の表を state に書き、件数を数え直して topic_checked
  を全部消してから入れ直し、最後に必ず save_topic_names を呼ぶ。import は指定の3つだけで、標準ライブラリ（json, sqlite3）以外は使っていない。diff
  は新規の topic_step.py 1ファイルだけで、テストも他のファイルも変わっていない。テストは実行できなかった（このレビューの環境にはシェルが無い）。代わりに
  work/tests/test_topic_step.py の5件を、topics.py・reading_store.py・db.py の実装に照らして一つずつ手でたどった。名前の並び（SQLite
  の ORDER BY は文字コード順で、料理 < 日常のこと < 映画）、日常のこと→日常の雑談の正規化、壊れた返事で別名の表が {} になる経路、AI を呼ばない経路のどれも、テストの期待値と一致する。実装担当の報告にある
  238 件 OK と矛盾する所見はない。軽微な点として _checked_names が空のとき None を返す扱いは、unchecked_names の判定上は指示の『空の集まり』と同じ結果になるので問題ない。
---
## Instructions

1回の処理の中で行う「話題の名前の整理」（ADR 0006）を1つの関数にして、新しいファイル `work/neplector/topic_step.py` に書く。
**受け入れのテスト `work/tests/test_topic_step.py` は Claude が書いてある。このテストは変えない**（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。
**ほかのファイルは変更しない**。標準ライブラリだけを使う。

ファイルの先頭の説明文：`"""話題の名前の整理（ADR 0006）：新しい名前が出たときだけ AI に似た名前をまとめさせ、shared.db の名前の表を作り直す。"""`

使ってよい import：`from .topics import canonical, consolidate, unchecked_names`、`from .reading_store import save_topic_names`、
`from .private_state import get_state, set_state`（`get_state(private, key) -> str | None`、`set_state(private, key, value)`）。

### `refresh_topic_names(private, shared, llm) -> bool`

AI を呼んだら True、呼ばなかったら False を返す。

1. **別名の表**：`get_state(private, "topic_aliases")` を `json.loads` した dict（無ければ `{}`）
2. **話題の件数**：`shared` のビュー `current_topics` から `SELECT DISTINCT raw_name, message_id` を読み、
   `(canonical(raw_name, 別名の表), message_id)` の組の重なりを除いて、名前ごとに数える（dict：名前 → 件数）
3. **前回見た名前**：`private` の `topic_checked` の `name` の集まり
4. `unchecked_names(件数, 前回見た名前)` が空でなく、かつ件数の名前が2つ以上なら、AI を呼ぶ：
   - `新しい表 = consolidate(件数, llm, 別名の表)`（`topics.py` の関数。名前と件数だけを AI に渡す）
   - `set_state(private, "topic_aliases", json.dumps(新しい表, ensure_ascii=False))`（AI の返事が壊れていて表が変わらなくても書く）
   - 新しい表で、2 の件数を数え直す
   - `topic_checked` を、数え直した件数の名前で置き換える（`with private:` の中で、全部消してから入れる）
   - 呼んだことにする（True）
5. 4 に当たらないときは、AI を呼ばない。`topic_checked` も別名の表も変えない（False）
6. 最後に、必ず `save_topic_names(shared, 別名の表（4 で変わったなら新しい表）)` で、名前の表を作り直す

## Acceptance Criteria

- `work/neplector/topic_step.py` に `refresh_topic_names(private, shared, llm)` がある
- Claude が書いた `work/tests/test_topic_step.py` が、変えないまま全部合格する
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
