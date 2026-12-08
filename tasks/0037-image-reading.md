---
id: '0037'
title: 画像を読む：指示文・返事の読み取り・文字と説明をまとめる（neplector/image_reading.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0063-read-images-with-local-ai.md
- work/neplector/labeling_prompt.py
protected_files:
- work/tests/test_image_reading.py
human_review: false
expected_outputs:
- work/neplector/image_reading.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_image_reading"
qwen_self_report: success
auto_check: pass
claude_review: needs_human
retry_count: 0
branch: task/0037-a2
attempt: 2
implementer_report: 前回の失敗の原因は実装の誤りです。describe_llm の呼び出しが try の中に入っていたため、AI 係が出した ValueError（ConnectionError
  などは別ですが、ValueError 系は）が「読めなかった」扱いで再実行され、2回目も失敗すると ImageReadingError に変換されてしまう。受け入れテストの
  test_value_error_from_describe_llm_is_not_asked_again が追加され、describe_llm の呼び出しを
  try の外に出し、try の中を parse_description だけに修正しました。それ以外の仕様（定数、parse_description の分岐、ImageReading、stdlib
  のみの import、テスト未変更）は満たしています。
last_changed_files:
- work/neplector/image_reading.py
review_reason: image_reading.py:66 に欠陥があります。2回目の describe_llm 呼び出しが、ValueError を捕まえる外側の
  try の中にあります。そのため、AI 係が2回目に ValueError を出すと ImageReadingError に変換されます。仕様の手順3は、describe_llm
  が出した例外はつかまえずそのまま出すことを求めています。前回の修正は1回目の呼び出しだけに効いており、2回目は直っていません。受け入れテストには、2回目の呼び出しで
  ValueError が出る場合を確かめるものがないため、17件すべて通っても、この違反は検出されません。修正案は、2回目の describe_llm を except
  ブロックの中の try の外に出すことです（reply = describe_llm(...) の後、parse_description を try で囲み、except
  の中で再度 describe_llm を呼び、その結果を別の try で読む形）。なお、この環境では Bash が使えず、テストの実行は確認できていません。判断はファイルを読んだ結果に基づきます。
resolved_directly: Qwen の2回目の版（task/0037-a2）を main に持ってきて、read_image を2回までのループに直した（describe_llm
  の呼び出しを try の外に）。2回目の呼び出しの ValueError のテストを足した。全テスト 1085 件 OK
---
## Instructions

人が貼った画像1枚を、AI 係の2つのモデルで読み、「種類・説明・写っている文字」の1組にまとめる部分を書く（ADR 0063）。
作るのは新しいファイル `work/neplector/image_reading.py` だけ。AI 係を HTTP で呼ぶ部分（`llm.py` の `make_image_llm`）は Claude が作ってある。
このファイルでは、AI 係を「`(指示文: str, 画像: bytes) -> str` の関数」として引数で受け取るだけで、`llm.py` は import しない。

**受け入れのテスト `work/tests/test_image_reading.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 決まり

- import してよいのは標準ライブラリ（`json`・`dataclasses`・`typing`）だけ
- 指示文に、特定のサービスの言葉を入れない（ADR 0001）。下の指示文をそのまま使う
- ファイルの先頭：

```python
"""画像を読む（ADR 0063）。文字は文字用のモデル（PaddleOCR）が元の大きさで、種類と説明は説明用のモデル（4B）が読む。

AI 係は引数で受け取る（`llm.make_image_llm` で作る `(指示文, 画像) -> 文字列` の関数。テストでは偽物）。
指示文を変えたら PROMPT_VERSION を上げる（ADR 0002 判断3）。読んだ結果には、この版が残る。
"""

from __future__ import annotations
```

### 1. 定数

```python
PROMPT_VERSION = "1"
KINDS = ("photo", "screenshot", "illustration", "document", "other")
DESCRIPTION_MAX_CHARS = 500   # 説明がこれより長ければ切る（説明用のモデルが書きすぎたとき）

DESCRIBE_PROMPT = """この画像について、次の形の JSON だけを返してください。ほかの文は書かないでください。
{"kind": "photo | screenshot | illustration | document | other のどれか",
 "description": "何が写っているかを、日本語で1〜2文"}"""
```

### 2. `class ImageReadingError(ValueError)`

説明用のモデルの返事が2回とも読めなかったときに出す。中身は `pass` でよい。

### 3. `ImageReading`

`@dataclass(frozen=True)`。欄は順に `kind: str`、`description: str`、`text: str`。

### 4. `parse_description(reply: str) -> tuple[str, str]`

説明用のモデルの返事から `(種類, 説明)` を返す。

1. 返事の中の最初の `{` から最後の `}` までを切り出して `json.loads` する。`{` か `}` が無い・読めない・辞書でないときは `ValueError`
   （`str.index` / `str.rindex` の `ValueError` と、`json.loads` の `json.JSONDecodeError`（`ValueError` の仲間）をそのまま出してよい）
2. 説明は `data["description"]`。文字列でない・無い・前後の空白を除くと空のときは `ValueError`。前後の空白を除き、先頭から `DESCRIPTION_MAX_CHARS` 文字までにする
3. 種類は `data["kind"]`。文字列なら前後の空白を除いて小文字にする。それが `KINDS` のどれかならそれ、そうでなければ（無い・文字列でない・知らない値）`"other"`

### 5. `read_image(image: bytes, text_llm, describe_llm) -> ImageReading`

`text_llm` と `describe_llm` は、どちらも `Callable[[str, bytes], str]`。

1. `text_llm("", image)` を呼び、返った文字列の前後の空白を除いたものを `text` にする（文字用のモデルは指示文を使わない）
2. `describe_llm(DESCRIBE_PROMPT, image)` を呼び、`parse_description` で読む。読めなければ（`ValueError`）、**もう1回だけ** `describe_llm` を呼んで読む。2回とも読めなければ `ImageReadingError`
3. `text_llm` と `describe_llm` が出した例外は、つかまえずにそのまま出す（`try` の中に入れるのは `parse_description` だけ）。`text_llm` が失敗したら `describe_llm` は呼ばない

## Acceptance Criteria

- `work/tests/test_image_reading.py` がすべて通る
- 作ったファイルは `work/neplector/image_reading.py` だけ。テストは変えていない
- import は標準ライブラリだけ（`neplector` のほかのモジュールも `ai_worker` も import しない）
