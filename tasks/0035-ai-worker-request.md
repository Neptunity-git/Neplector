---
id: '0035'
title: AI 係の受付：OpenAI 互換の依頼を読む（ai_worker/request.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0063-read-images-with-local-ai.md
- work/ai_worker/__init__.py
protected_files:
- work/tests/test_ai_worker_request.py
human_review: false
expected_outputs:
- work/ai_worker/request.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_ai_worker_request"
qwen_self_report: success
auto_check: pass
claude_review: needs_human
retry_count: 0
branch: task/0035-a1
attempt: 1
implementer_report: work/ai_worker/request.py を作成しました。BadRequest、Message、ChatRequest、parse_chat_request
  を実装し、受け入れのテスト work/tests/test_ai_worker_request.py に従って検証しました。
last_changed_files:
- work/ai_worker/request.py
review_reason: 'WSL の Claude のログインが切れています。WSL で `claude` を起動して `/login` してください（これは利用枠切れではありません）:
  Failed to authenticate: OAuth session expired and could not be refreshed'
human_approval: approved
---
## Instructions

AI 係の箱に置く「受付」（ADR 0063 判断3 の追記）が受け取る依頼の本文（OpenAI 互換の `POST /v1/chat/completions` の JSON）を読み、
決まった形のデータにする。作るのは新しいファイル `work/ai_worker/request.py` だけ。HTTP の部分は Claude が別に作る。

**受け入れのテスト `work/tests/test_ai_worker_request.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 決まり

- import してよいのは標準ライブラリだけ（`base64`・`binascii`・`json`・`dataclasses`）。`neplector` を import しない
- ファイルの先頭：

```python
"""受付が受け取る依頼（OpenAI 互換の chat.completions の本文）を読む（ADR 0063 判断3 の追記）。画像は data: の URL（base64）だけを受ける。"""

from __future__ import annotations
```

- **エラーの文に、依頼の中身（文・URL・role の値など）を入れない**。何が正しくないか（「model がありません」など）だけを書く

### 1. `class BadRequest(ValueError)`

依頼の形が正しくないときに投げる。中身は無くてよい（`pass`）。

### 2. データの形（`@dataclass(frozen=True)`）

```python
@dataclass(frozen=True)
class Message:
    role: str
    text: str
    images: tuple[bytes, ...]

@dataclass(frozen=True)
class ChatRequest:
    model: str
    messages: tuple[Message, ...]
    temperature: float | None
    max_tokens: int | None
    json_mode: bool
```

### 3. `parse_chat_request(body: bytes) -> ChatRequest`

上から順に確かめ、正しくなければ `BadRequest`（理由の文つき）を投げる。

1. `body` を UTF-8 として読み、`json.loads` する。読めなければ（`UnicodeDecodeError`・`ValueError`）`BadRequest`。結果が辞書でなければ `BadRequest`
2. `"model"`：空でない文字列。そうでなければ `BadRequest`
3. `"messages"`：空でないリスト。そうでなければ `BadRequest`
4. `"stream"` が `True` なら `BadRequest`（「stream は使えません」）。`False`・無しはよい
5. `"temperature"`：無い・`None` なら `None`。`int` か `float`（**`bool` は除く**）なら `float(値)`。それ以外は `BadRequest`
6. `"max_tokens"`：無い・`None` なら `None`。1以上の `int`（**`bool` は除く**）ならそのまま。それ以外は `BadRequest`
7. `"response_format"`：無い・`None` なら `json_mode=False`。辞書で `"type"` が `"json_object"` なら `True`、`"text"` なら `False`。それ以外は `BadRequest`
8. `messages` の1つずつを `Message` にする（順番はそのまま。下の「メッセージの読み方」）
9. ほかのキー（`"user"`・`"top_p"` など）は無視する

### メッセージの読み方

- 辞書でなければ `BadRequest`。`"role"` は `"system"`・`"user"`・`"assistant"` のどれか。そうでなければ `BadRequest`
- `"content"` が文字列なら `Message(role, content, ())`
- `"content"` がリストなら、部品を順に読む。リストでも文字列でもなければ `BadRequest`
  - 部品が辞書でなければ `BadRequest`
  - `{"type": "text", "text": 文字列}`：文を集める（`"text"` が文字列でなければ `BadRequest`）
  - `{"type": "image_url", "image_url": …}`：`image_url` が辞書ならその `"url"`、文字列ならそれ自身を URL とする。URL が文字列でなければ `BadRequest`
  - それ以外の `type` は `BadRequest`
  - 文は `"\n"` でつなぐ（無ければ `""`）。画像は出てきた順のタプル
- URL の読み方：最初の `","` の前が `data:` で始まり `;base64` で終わること（`str.partition(",")` で分け、`","` が無ければ正しくない）。
  `,` の後ろを `base64.b64decode(…, validate=True)` で読む。読めなければ（`binascii.Error`・`ValueError`）`BadRequest`。読んだ結果が空なら `BadRequest`。
  `https://…` などの URL は取りに行かずに `BadRequest`（箱はインターネットに出ない）
