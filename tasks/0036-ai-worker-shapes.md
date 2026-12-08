---
id: '0036'
title: AI 係の受付：Ollama に渡す形・返事の形・縮める大きさ（ai_worker/shapes.py）
status: done
depends_on:
- '0035'
gpu_need: none
tool: code
context_files:
- docs/decisions/0063-read-images-with-local-ai.md
- work/ai_worker/__init__.py
protected_files:
- work/tests/test_ai_worker_shapes.py
human_review: false
expected_outputs:
- work/ai_worker/shapes.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_ai_worker_shapes"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 0
branch: task/0036-a1
attempt: 1
implementer_report: work/ai_worker/shapes.py を作成しました。to_ollama_body, ollama_reply,
  chat_response, error_body, fit_within の5関数を、指示の仕様と受け入れテストの期待値に合わせて実装しています。
last_changed_files:
- work/ai_worker/shapes.py
review_reason: shapes.py が指示どおり5関数を実装し、受け入れテスト work/tests/test_ai_worker_shapes.py
  の期待値と照合して一致することを確認した（to_ollama_body の images・options の扱い、ollama_reply の ValueError
  条件とトークン数の 0 置換、chat_response の usage 合計、error_body、fit_within の計算手順と 1 未満の ValueError。fit_within
  の 4000x3000→(1154,866)、1170x20000→(241,4134)、(1,5e6)→(1,1e6) も手計算で一致）。import は base64・math
  と ..request の ChatRequest のみで neplector は import していない。先頭の docstring と __future__
  import も指定どおり。差分は shapes.py の新規追加 1 件だけで、テストは変更されていない。Bash を使えず実行はしていないので、テスト合格は実装担当の報告と手計算による照合に基づく。
---
## Instructions

AI 係の箱に置く「受付」（ADR 0063 判断3 の追記）で使う、形を作る・読むだけの関数を書く。
作るのは新しいファイル `work/ai_worker/shapes.py` だけ。HTTP と Ollama・PaddleOCR を呼ぶ部分は Claude が別に作る。

**受け入れのテスト `work/tests/test_ai_worker_shapes.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 決まり

- import してよいのは標準ライブラリ（`base64`・`math`）と `from .request import ChatRequest`（タスク 0035 で作った `work/ai_worker/request.py`。中を見る）だけ。`neplector` を import しない
- ファイルの先頭：

```python
"""受付の形を作る・読む（ADR 0063 判断3 の追記）。箱の中の Ollama に渡す形、Ollama の返事、受付の返事（OpenAI 互換）、画像を縮める大きさ。"""

from __future__ import annotations
```

### 1. `to_ollama_body(request: ChatRequest, num_thread: int | None) -> dict`

Ollama の `/api/chat` に渡す辞書を作る。

- `"model"`：`request.model`
- `"messages"`：`request.messages` の順に `{"role": m.role, "content": m.text}`。`m.images` があれば `"images"` に、それぞれを `base64.b64encode(…).decode("ascii")` したリストを足す（無ければ `"images"` のキーを入れない）
- `"stream": False`、`"think": False`
- `request.json_mode` が真なら `"format": "json"`（偽ならキーを入れない）
- `"options"`：辞書。`num_thread` が `None` でなければ `"num_thread"`、`request.temperature` が `None` でなければ `"temperature"`、`request.max_tokens` が `None` でなければ `"num_predict"`（値は `max_tokens`）。どれも無ければ空の辞書

### 2. `ollama_reply(data: object) -> tuple[str, int, int]`

Ollama の返事（JSON を読んだもの）から `(文, 読んだトークン数, 書いたトークン数)` を返す。

- `data` が辞書で、`data["message"]` が辞書で、`data["message"]["content"]` が文字列のとき、その文字列。そうでなければ `ValueError`
- 読んだトークン数は `data["prompt_eval_count"]`、書いたトークン数は `data["eval_count"]`。無い・`int` でない（`bool` も含めない）ときは 0

### 3. `chat_response(model: str, content: str, prompt_tokens: int, completion_tokens: int, created: int, response_id: str) -> dict`

受付の返事（OpenAI 互換）。形はこのとおり：

```python
{"id": response_id, "object": "chat.completion", "created": created, "model": model,
 "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
 "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens}}
```

### 4. `error_body(message: str, kind: str) -> dict`

`{"error": {"message": message, "type": kind}}` を返す。

### 5. `fit_within(width: int, height: int, max_pixels: int) -> tuple[int, int]`

画像を、縦横の比を保って、画素の数（幅×高さ）が `max_pixels` 以下になる大きさを返す。**この計算のとおりに書く**（テストの数はこの計算で出している）：

1. `width`・`height`・`max_pixels` のどれかが1より小さければ `ValueError`
2. `width * height <= max_pixels` なら `(width, height)` をそのまま返す
3. `scale = math.sqrt(max_pixels / (width * height))`、`w = max(1, math.floor(width * scale))`、`h = max(1, math.floor(height * scale))`
4. それでも `w * h > max_pixels`（片方を1に切り上げたとき）なら、`w <= h` のとき `h = max_pixels // w`、そうでなければ `w = max_pixels // h`
5. `(w, h)` を返す
