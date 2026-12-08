---
id: '0023'
title: 発言から事実を読み出す（models.py の Message に欄を足し、collector.py で落とさない）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/models.py
- work/neplector/collector.py
protected_files:
- work/tests/test_message_facts.py
human_review: false
expected_outputs:
- work/neplector/models.py
- work/neplector/collector.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0023-a1
attempt: 1
qwen_self_report: success
implementer_report: models.py に Poll dataclass・Message の新欄・find_links・poll/添付/メンション/転送の読み取りを追加し、collector.py
  の _build_message を dataclasses.replace に変更した。受け入れテスト work/tests/test_message_facts.py
  は変更していない。
last_changed_files:
- work/neplector/models.py
- work/neplector/collector.py
auto_check: pass
review_reason: models.py と collector.py の実装を読み、受け入れテスト test_message_facts.py の各期待値（編集日時の
  UTC 変換、転送時の reply_to_id=None、添付の種類、メンションの順、find_links の URL 抽出と末尾記号の除去、投票の読み取り、_build_message
  の replace による欄の保持）と一致することを確かめた。テストは変更されておらず、変更は指示された2ファイルだけ。実行はできなかったが、静的な読み取りで矛盾は見つからなかった。
claude_review: pass
---
## Instructions

Discord の発言（API の message オブジェクト）から、リンク・添付の種類・メンション・ピン留め・投票・スタンプ・転送・編集の日時を読み出す
（`docs/decisions/0014-more-facts.md` 判断1・`docs/decisions/0019-facts-before-backfill.md` 判断3）。台帳への書き込みは次のタスクで行う。ここでは読み出すだけ。
**受け入れのテスト `work/tests/test_message_facts.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `models.py`・`collector.py` の2つだけ。標準ライブラリだけを使う。

### 1. `models.py`

**`Poll`（新しい dataclass、`frozen=True`。`Message` の前に置く）**：`question: str`、`answers: tuple[tuple[int, str], ...]`（選択肢の番号と文）、
`expires_at: datetime | None`、`multiselect: bool`。

**`Message` に欄を足す**（`author_name` の後ろ。どれも既定値を付け、今の作り方（新しい欄を渡さない）がそのまま動くようにする）：

| 欄 | 型と既定値 | `parse_message` での読み方（`raw` は Discord の message オブジェクト） |
|---|---|---|
| `edited_at` | `datetime \| None = None` | `raw.get("edited_timestamp")` があれば `_parse_timestamp` で UTC に |
| `pinned` | `bool = False` | `bool(raw.get("pinned", False))` |
| `sticker` | `bool = False` | `raw.get("sticker_items")` が空でない |
| `forwarded` | `bool = False` | `message_reference` の `type` が 1（転送）。**転送のときは `reply_to_id` を None にする**（転送は返信ではない。今は返信として数えている）。`type` が無いか 0 なら、今までどおり返信 |
| `attachment_kinds` | `tuple[str, ...] = ()` | `raw.get("attachments")` の1つずつ、`content_type` が `image/`・`video/`・`audio/` で始まればそれぞれ `"image"`・`"video"`・`"audio"`、それ以外（無いときも）は `"other"`。並びは添付の順 |
| `mentions` | `tuple[tuple[str, str], ...] = ()` | `raw.get("mentions")` の人ごとに `("user", str(id))`、続けて `raw.get("mention_roles")` ごとに `("role", str(id))`、`raw.get("mention_everyone")` が真なら最後に `("everyone", "")` |
| `links` | `tuple[str, ...] = ()` | `find_links(本文)` |
| `poll` | `Poll \| None = None` | `raw.get("poll")` が無ければ None。あれば `question` ＝ `poll["question"]["text"]`、`answers` ＝ 選択肢ごとに `(int(answer_id), poll_media の text（無ければ ""）)`、`expires_at` ＝ `expiry`（None なら None）、`multiselect` ＝ `allow_multiselect`（無ければ False） |

転送された中身（`message_snapshots`）は読まない（`content` は今までどおり `raw["content"]`）。

**`find_links(text: str) -> tuple[str, ...]`（新しい関数）**：本文から `http://`・`https://` で始まる URL を、出てきた順に、重なりなく返す。

- URL は、空白・`<`・`>`・`(`・`)`・`[`・`]` の手前まで（`<https://…>` や `[文](https://…)` の書き方に対応するため）
- 末尾の `.`・`,`・`!`・`?`・`;`・`:`・`'`・`"` は取り除く
- 同じ URL が2回出たら1つにする

### 2. `collector.py`

`_build_message` の最後で、リアクションの人を足した `Message` を作り直すところ（`type(message)(id=message.id, ...)` と欄を1つずつ書いている部分）を、
`dataclasses.replace(message, reactions=tuple(new_reactions))` にする。今のままだと、新しい欄が作り直しで消える。

### 気をつけること

- テストの ID・文字列を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
