---
id: '0017'
title: 落ち着いた会話を1つずつ読み、どこまで読んだかを覚える（conversation_reader.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/conversations.py
- work/neplector/window_reader.py
- work/neplector/labeling.py
- work/neplector/reading_store.py
- work/neplector/thread_loader.py
- work/neplector/db.py
protected_files:
- work/tests/test_conversation_reader.py
human_review: false
expected_outputs:
- work/neplector/conversation_reader.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0017-a1
attempt: 1
qwen_self_report: success
implementer_report: conversation_reader.py を作成しました。受け入れテスト test_conversation_reader.py
  を実行して確認してください。
last_changed_files:
- work/neplector/conversation_reader.py
auto_check: pass
review_reason: conversation_reader.py の実装は指示の手順 1〜6 と一致し、差分は新規ファイル1つだけ（テストと他ファイルは無変更）。import
  は許可リストの範囲で標準ライブラリのみ。関数の呼び出し先（pick_conversations, analyze_transcripts, save_reading,
  load_threads, filter_thread, render_transcripts, assign_pseudonyms）のシグネチャも一致。テストの主な場面を読み解いて確認した：会話ごとの文脈範囲と先頭発言の補い、m1
  / m3 の番号づけ、gap=1時間の設定の通し、未読のカーソルからの続き、2回失敗した会話の扱い（読めた会話だけ保存、カーソルは進める）、read_until
  の更新、oldest_unread の値は、いずれもテストの期待と合う。実装担当の報告では 277 件のテストが OK。ただし、この環境では Bash が使えず、テストを自分で再実行していないため、テスト結果は実装担当の報告と私の読解に基づく。細かい点として、AI
  に渡す範囲の位置取りに list.index（dataclass の == 比較）を使っているが、ID が一意なので結果は正しい。
claude_review: pass
---
## Instructions

AI の読み取りを、12時間の区切りごと（`window_reader.py`）から、**会話が落ち着いたら1つずつ読む**形にする（ADR 0015 判断2）。
そのための関数を、新しいファイル `work/neplector/conversation_reader.py` に書く。`window_reader.py` は消さない（後のタスクで入れ替える）。
**受け入れのテスト `work/tests/test_conversation_reader.py` は Claude が書いてある。このテストは変えない**（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。
**ほかのファイルは変更しない**。標準ライブラリだけを使う。AI は引数の関数を呼ぶだけ。

ファイルの先頭の説明文：`"""会話が落ち着いたら読む（ADR 0015 判断2）：スレッドごとに、まだ読んでいない発言から落ち着いた会話を選び、1つずつ AI に読ませて shared.db に書く。"""`

使ってよい import：`from .conversations import pick_conversations`、`from .labeling import analyze_transcripts`、
`from .labeling_prompt import PROMPT_VERSION`、`from .preprocess import assign_pseudonyms, filter_thread`、`from .reading_store import save_reading`、
`from .thread_loader import load_threads`、`from .transcript import render_transcripts`、`from dataclasses import dataclass, replace`。

**どこまで読んだか**：`private.db` の表 `read_cursors`（`thread_id` TEXT 主キー, `read_until` TEXT）。`db.py` にもうある。
`read_until` は、そのスレッドで最後に読んだ（読もうとした）発言の `created_at` を `datetime.isoformat()` にした文字列。行が無いスレッドは、まだ1つも読んでいない。

### 1. `ReadResult`（`@dataclass(frozen=True)`）

```python
@dataclass(frozen=True)
class ReadResult:
    conversations: int               # 読もうとした会話のまとまりの数
    transcripts: int                 # AI に渡した会話の文章の数（読めたもの ＋ 2回とも読めなかったもの）
    failed: int                      # 2回とも読めなかった文章の数
    labels: int                      # save_reading に渡した印の数
    oldest_unread: datetime | None   # 読み終わったあとも、まだ読んでいない発言のうち、いちばん古い時刻（無ければ None）
```

### 2. `read_conversations(private, shared, llm, model, now, excluded, known_topics=(), gap=timedelta(hours=2), span=timedelta(hours=24), max_messages=100, context_messages=20, max_chars=6000) -> ReadResult`

1. `read_cursors` を全部読み、`{thread_id: datetime}` にする（`datetime.fromisoformat`）
2. **まだ読んでいない発言の、いちばん古い時刻**を探す：`SELECT thread_id, created_at FROM messages WHERE counted = 1` の行のうち、
   そのスレッドの `read_until` より後（`read_until` が無ければ全部）のもの。1つも無ければ `ReadResult(0, 0, 0, 0, None)` を返す
3. `load_threads(private, shared, その時刻, now + timedelta(days=1))` でスレッドを組み立て、**`thread.id` の順**に並べる
4. スレッドごとに：
   - まだ読んでいない発言 `unread` ＝ `thread.messages` のうち `created_at` が `read_until` より後のもの（`read_until` が無ければ全部）
   - `pick_conversations(unread, now, gap, span, max_messages)` で、読んでよい会話を選ぶ
   - 会話（`conversation`）ごとに、古い順に：
     a. **AI に渡す範囲**：`thread.messages` の中の、会話の最初の発言の位置を `i`、最後の発言の位置を `j` として、
        `begin = max(0, i - context_messages)`、`kept = list(thread.messages[begin : j + 1])`。`begin > 0` なら、`kept` の先頭に `thread.messages[0]`（スレッドの最初の発言）を入れる
        （`window_reader.trim_thread` と同じ考え方）
     b. `pseudonyms = assign_pseudonyms([m.author_id for m in kept])`、`filtered = filter_thread(replace(thread, messages=tuple(kept)), frozenset(excluded))`、
        `transcripts = render_transcripts(filtered, pseudonyms, max_chars)`
     c. `readable = {m.id for m in conversation}`、`results, failed = analyze_transcripts(transcripts, llm, tuple(known), readable)`。
        `known` は `list(known_topics)` から始め、読めた結果の話題の名前で、まだ無いものを後ろに足していく（次の会話に渡すため）
     d. `results` が空でなければ、`save_reading(shared, conversation[0].created_at, conversation[-1].created_at, model, PROMPT_VERSION, now,
        [scene for _, scene in results if scene.message_ids], [label for labels, _ in results for label in labels], set(excluded))`
     e. 読めても読めなくても、`read_cursors` のそのスレッドの行を `conversation[-1].created_at.isoformat()` にする
        （`INSERT ... ON CONFLICT(thread_id) DO UPDATE SET read_until = excluded.read_until`、`with private:` の中で）。読めなかった会話は、読み直さない
     f. 数える：`conversations += 1`、`transcripts += len(results) + failed`、`failed += failed`、`labels += 渡した印の数`
5. `oldest_unread`：全部のスレッドについて、4 のあとにまだ読んでいない発言（`unread` のうち、最後に読んだ会話の最後の発言より後のもの）の
   `created_at` のいちばん古いもの。無ければ None
6. `ReadResult` を返す

### 気をつけること

- テストの ID・時刻・本文・返事を作り替えない。テストを読んで、期待している値をそのまま確かめる
- `analyze_transcripts` の `readable` は、実際のメッセージ ID の集合（`m3` ではない）
- SQL の文字列を複数行で書くときは、`"""` を使う
