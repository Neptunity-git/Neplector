---
id: 0038
title: 画像を読む順番待ちの表：積む・取り出す・結果を書く・失敗を数える（neplector/image_queue.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0063-read-images-with-local-ai.md
- work/neplector/image_reading.py
- work/neplector/db.py
protected_files:
- work/tests/test_image_queue.py
human_review: false
expected_outputs:
- work/neplector/image_queue.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_image_queue"
branch: task/0038-a1
attempt: 1
qwen_self_report: success
implementer_report: 'work/neplector/image_queue.py を新規作成しました。fill_queue / take_waiting
  / mark_done / mark_failed / read_waiting と定数・データクラスを実装し、受け入れテスト work/tests/test_image_queue.py
  は変更していません。

  （仕組みの注記：4回目の生成で、自動テストに合格した。段: qwen）'
last_changed_files:
- work/neplector/image_queue.py
auto_check: pass
review_reason: work/neplector/image_queue.py を仕様と1行ずつ照合しました。定数・QueuedImage・ReadSummary
  の形、fill_queue の4条件と INSERT OR IGNORE、take_waiting の並び順、mark_done の2表への書き込みと spoiler
  の扱い、mark_failed の表の回数と諦め条件と500字の切り詰め、read_waiting の None・permanent・非permanent での中断・ほかの例外を通す扱いは、すべて指示どおりです。import
  は標準ライブラリと .image_reading・.llm のみ。ImageReading の欄 (kind/description/text) と ImageLlmError.permanent
  は実際のファイルと一致します。テストは読んで、各テストの期待値と実装の動きが合うことを確認しました。Bash が使えないため再実行はしていませんが、実装担当の報告では27件合格です。テストと
  db.py は変更されていません。画像の中身や読んだ文字をログや例外に出す箇所もありません。
claude_review: pass
---
## Instructions

人が貼った画像を「順番待ちの表」に積み、少しずつ読む部分を書く（ADR 0063 判断4 とその追記・判断5）。
作るのは新しいファイル `work/neplector/image_queue.py` だけ。表（`private.db` の `image_queue`、`shared.db` の `image_readings`・`image_texts`）は
Claude が `work/neplector/db.py` に作ってある。画像を読む部分（`image_reading.read_image`）と、AI 係の失敗（`llm.ImageLlmError`）も作ってある。

**受け入れのテスト `work/tests/test_image_queue.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 決まり

- import してよいのは標準ライブラリ（`sqlite3`・`dataclasses`・`datetime`・`typing`）と、`.image_reading`（`PROMPT_VERSION`・`ImageReading`・`ImageReadingError`・`read_image`）と `.llm`（`ImageLlmError`）だけ
- 日時は、引数の `now`（`datetime`）を `now.astimezone(timezone.utc).isoformat()` にした文字列で書く（例 `2026-12-05T03:00:00+00:00`）
- 書くときは `with private:` / `with shared:` で囲む（途中で失敗しても半分だけ書かれないように）
- 画像の中身・読んだ文字を、ログや例外の文に出さない
- ファイルの先頭：

```python
"""画像を読む順番待ちの表（ADR 0063 判断4・5）。

積む：30分ごとの処理の初めに、記録済みの添付から、人が貼った静止画を積む（取り込みのコードは変えない）。
読む：貼られた古い順に取り出し、画像を取り寄せて読み、結果を shared.db に書く。
失敗：受付が中身を見て断った（permanent）なら、その場で諦める。ほかは回数を数え、MAX_ATTEMPTS 回で諦める。
受付に届かない・時間切れのときは、その回の残りは試さない（待っている全部の回数が増えないように）。
"""

from __future__ import annotations
```

### 1. 定数とデータの形

```python
MAX_ATTEMPTS = 5
STATIC_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")   # GIF は読まない（ADR 0063 判断1）
ERROR_MAX_CHARS = 500
```

- `QueuedImage`：`@dataclass(frozen=True)`。欄は順に `message_id: str`、`attachment_id: str`、`created_at: str`、`attempts: int`
- `ReadSummary`：`@dataclass(frozen=True)`。欄は順に `done: int`、`failed: int`、`gave_up: int`、`stopped: bool`

### 2. `fill_queue(private, shared, read_from: str, excluded: Collection[str], now: datetime) -> int`

`shared.db` の添付から、次をすべて満たすものを `image_queue` に積み、**新しく積んだ数**を返す。

- `attachment_files.kind = 'image'` で、`content_type` が `STATIC_IMAGE_TYPES` のどれか
- 同じ (message_id, attachment_id) の行が `attachment_names` にある（人の発言の添付）
- `attachment_names.created_at >= read_from`（文字列のまま比べる）
- その発言（`messages`）の `author_id` が `excluded` に入っていない（`messages` に行が無ければ積んでよい）

積む行：`created_at` は `attachment_names.created_at`、`queued_at` と `updated_at` は `now`、`status` は `'waiting'`、`attempts` は 0、`last_error` は NULL。
**もう表にある画像は、状態も回数も変えない**（`INSERT OR IGNORE`）。

### 3. `take_waiting(private, limit: int) -> list[QueuedImage]`

`status = 'waiting'` の行を、`created_at`・`message_id`・`attachment_id` の順に並べて、最大 `limit` 件を返す。表は変えない。

### 4. `mark_done(private, shared, item: QueuedImage, reading: ImageReading, text_model: str, describe_model: str, now) -> int`

1. `shared` の `attachment_files` からその添付の `spoiler` を読む（行が無ければ 0）
2. `shared` の `image_readings` に1行足す：`message_id`・`attachment_id`・`kind`（`reading.kind`）・`spoiler`・`text_model`・`describe_model`・`prompt_version`（`image_reading.PROMPT_VERSION`）・`read_at`（`now`）
3. 同じ `with shared:` の中で、`image_texts` に1行足す：`image_reading_id`（2で足した行の番号＝`cursor.lastrowid`）・`message_id`・`attachment_id`・`created_at`（`item.created_at`）・`text`（`reading.text`）・`description`（`reading.description`）
4. `private` の `image_queue` のその行を、`status = 'done'`・`last_error = NULL`・`updated_at = now` にする（`attempts` は変えない）
5. 2で足した行の番号を返す

同じ画像を2回読んだら、結果の行は2つになる（古い結果を消さない）。

### 5. `mark_failed(private, item: QueuedImage, error: str, permanent: bool, now) -> bool`

1. 回数は**表の今の `attempts`** に1を足したもの（表に行が無ければ `item.attempts + 1`）
2. `permanent` が真、または回数が `MAX_ATTEMPTS` 以上なら諦める（`status = 'gave_up'`）。そうでなければ `'waiting'` のまま
3. `attempts`・`status`・`last_error`（`error` の先頭 `ERROR_MAX_CHARS` 文字）・`updated_at`（`now`）を書く
4. 諦めたら `True`、まだ待つなら `False` を返す

### 6. `read_waiting(private, shared, fetch, text_llm, describe_llm, text_model: str, describe_model: str, limit: int, now) -> ReadSummary`

`fetch` は `Callable[[QueuedImage], bytes | None]`（画像を取り寄せる。`None` は発言か画像がもう無い）。`text_llm`・`describe_llm` は `read_image` に渡す関数。

`take_waiting(private, limit)` の1件ずつ、順に：

1. `image = fetch(item)`。`None` なら `mark_failed(..., "画像が見つかりません", True, now)` で諦め、次へ
2. `read_image(image, text_llm, describe_llm)` で読む
   - 読めたら `mark_done` し、次へ
   - `ImageLlmError` なら `mark_failed(..., str(エラー), エラー.permanent, now)`。**`permanent` が偽なら、そこで止める**（残りは試さない。`stopped = True`）。真なら次へ
   - `ImageReadingError` なら `mark_failed(..., str(エラー), False, now)` で数え、次へ
3. ほかの例外（`fetch` が出したものも）は、つかまえずにそのまま出す

返す `ReadSummary`：`done` は読めた数。`mark_failed` が `True` を返した数を `gave_up`、`False` を返した数を `failed`。`stopped` は 2 で止めたとき `True`。

## Acceptance Criteria

- `work/tests/test_image_queue.py` がすべて通る
- 作ったファイルは `work/neplector/image_queue.py` だけ。テストと `db.py` は変えていない
- import は標準ライブラリと、`.image_reading`・`.llm` の上に書いたものだけ
