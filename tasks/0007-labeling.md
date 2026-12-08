---
id: '0007'
title: AI の返事を確かめて「発言ごとの印」にする・会話のまとまりを順に読む（labeling.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/reading.py
- work/neplector/transcript.py
- work/neplector/scene.py
- work/neplector/labeling_prompt.py
- work/neplector/judge.py
- docs/decisions/0010-per-message-labels.md
human_review: false
expected_outputs:
- work/neplector/labeling.py
- work/tests/test_labeling.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 1
branch: task/0007-a2
attempt: 2
implementer_report: 原因は実装の誤りでした。指示では「置き換え先は仮名ではなく user_id（例：メンバーA → {user:uA}）」と明記されており、さらに
  str.replace を続けて二重置き換え（{{メンバーA}B}）になる問題も指摘されていました。実装を re.compile + pattern.sub に修正し、置き換え先を
  {user:ユーザーID} に変更しました。テストの期待値も、指示の例（{user:uA} 等）に合わせて修正しました。
last_changed_files:
- work/neplector/labeling.py
- work/tests/test_labeling.py
review_reason: labeling.py と test_labeling.py の2ファイルだけが新規追加され、他ファイルは変更されていない。LabelResponseError・parse_labels・parse_response・analyze_transcripts
  は名前と引数が指示どおり。parse_labels の捨て方（非 dict、未知の label、不正な message、自分あての celebration/gratitude、重複）、answer
  の target_message の扱い（違う投稿者のときだけ残し、項目は捨てない）、理由の整形（strip、長い仮名から1回の sub で {user:ユーザーID}
  に置換、200文字で切る）は指示どおり。parse_response のコードブロック処理と LabelResponseError の条件、analyze_transcripts
  の再試行と失敗数、known_topics への追加も指示どおり。テストは指示の例を実際に検証しており、期待値は指示の形式（{user:uA} など）に合わせてある。
---
## Instructions

AI の読み取りの返事（JSON の文字列）を確かめて、`reading.Label` と `scene.Scene` にする関数を、新しいファイル `work/neplector/labeling.py` に書き、
テストを `work/tests/test_labeling.py` に書く。**ほかのファイルは変更しない**（`judge.py` は古い形の参考。変えない・import しない）。標準ライブラリだけを使う。

ファイルの先頭の説明文：`"""AI の読み取りの返事を確かめて、発言ごとの印（Label）と場面（Scene）にする（ADR 0010）。確かめられないものは捨てる。"""`

使ってよい import：`from .labeling_prompt import build_prompt`、`from .reading import LABELS, Label`、`from .scene import Scene, parse_scene`、`from .transcript import Transcript`。

`Transcript` の中身（`transcript.py` を見る）：`pseudonym_to_user`（仮名 → user_id。例 `{"メンバーA": "uA"}`）、
`local_to_message`（発言の番号 → 本当の発言 ID。例 `{"m1": "id1"}`）、`local_to_author`（発言の番号 → 投稿者の user_id）。

### 1. `class LabelResponseError(Exception)`

返事が決まった形でないとき（JSON として読めない、`labels` が配列でない）に出す。

### 2. `parse_labels(data: dict, transcript: Transcript) -> list[Label]`

`data["labels"]` の項目を1つずつ確かめて、`Label` の並びにする（元の順番のまま）。次のどれかに当たる項目は捨てる（例外にしない）：

- 項目が dict でない
- `label` が `LABELS` に無い
- `message`（発言の番号）が文字列でない、または `transcript.local_to_message` に無い
- `label` が `"celebration"` か `"gratitude"` で、`target_member` が文字列でない・`transcript.pseudonym_to_user` に無い・
  その人が印を付けた発言の投稿者と同じ（自分あて）
- 同じ `(発言 ID, label)` の組を、すでに受け取った（最初の1つだけ使う）

捨てなかった項目は `Label(message_id, label, target_user_id, target_message_id, reason)` にする：

- `message_id`：`local_to_message[message]`
- `target_user_id`：`celebration`・`gratitude` のときだけ `pseudonym_to_user[target_member]`。ほかの印は None
- `target_message_id`：`answer` のときだけ。`target_message` が文字列で、`local_to_message` にあり、その発言の投稿者が印を付けた発言の投稿者と違えば、
  `local_to_message[target_message]`。それ以外は None（**印は捨てない**）。ほかの印は None
- `reason`：文字列でなければ `""`。文字列なら、前後の空白を取り、仮名を `{user:ユーザーID}` に置き換え（ADR 0007）、200文字より長ければ先頭の200文字にする。
  置き換えは、**長い仮名から順に**行う（「メンバーAB」を「メンバーA」より先に置き換える。そうしないと「{user:uA}B」になる）
  - **置き換え先は仮名ではなく user_id**：`"{user:" + transcript.pseudonym_to_user[仮名] + "}"`。例：`メンバーA` → `{user:uA}`（`{メンバーA}` ではない）
  - `str.replace` を仮名ごとに続けると、置き換えた後の文字列をまた置き換えてしまう。次の形で、1回の `sub` にする：
    `pattern = re.compile("|".join(re.escape(p) for p in sorted(transcript.pseudonym_to_user, key=len, reverse=True)))`、
    `pattern.sub(lambda m: "{user:" + transcript.pseudonym_to_user[m.group(0)] + "}", text)`（仮名が1つも無ければ置き換えない）
  - （1回目の試行の誤り：`{メンバーAB}` の形にし、さらに `{{メンバーA}B}` と二重に置き換えていた。テストの期待値もタスクの表のとおりに直す）

### 3. `parse_response(response: str, transcript: Transcript) -> tuple[list[Label], Scene]`

- 返事がコードブロック（` ```json ... ``` ` や ` ``` ... ``` `）で囲まれていれば、中身だけを使う。
  正規表現は `re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n?\s*```\s*$", re.DOTALL)`（`judge.py` の `_CODE_BLOCK_RE` と同じ）
- JSON として読めなければ `LabelResponseError`。読めても dict でない、または `labels` が配列（list）でなければ `LabelResponseError`
- `(parse_labels(data, transcript), parse_scene(data.get("scene"), transcript))` を返す（場面は、形がおかしくても `parse_scene` が例外にしない）

### 4. `analyze_transcripts(transcripts, llm, known_topics=()) -> tuple[list[tuple[list[Label], Scene]], int]`

- `llm` は「依頼文の文字列 → 返事の文字列」の関数。`transcripts` の1つごとに、`build_prompt(transcript, tuple(known))` で依頼文を作って呼ぶ
- `parse_response` が `LabelResponseError` を出したら、同じ依頼文でもう1回だけ呼ぶ。2回とも出たら、そのまとまりは結果に入れず、失敗の数を1増やす
- 読めたら `(labels, scene)` を結果に足し、`scene.topics` の名前のうち `known` にまだ無いものを、順に `known` に足す（同じ実行の後のまとまりに「すでにある話題」として渡す）
- `known` の最初は `list(known_topics)`
- `(結果の並び, 失敗の数)` を返す

## Acceptance Criteria

- `work/neplector/labeling.py` に `LabelResponseError`・`parse_labels`・`parse_response`・`analyze_transcripts` があり、名前と引数が上のとおり
- テストでは、次の `Transcript` を使う（テストのファイルにそのまま書いてよい）：

```python
from neplector.transcript import Transcript

T = Transcript(
    text="m1 メンバーA 09:00: 設定がわからない\nm2 メンバーB 09:05 ↩m1: こうすればいいよ\nm3 メンバーA 09:06: ありがとう！",
    pseudonym_to_user={"メンバーA": "uA", "メンバーB": "uB", "メンバーAB": "uAB"},
    local_to_message={"m1": "id1", "m2": "id2", "m3": "id3"},
    local_to_author={"m1": "uA", "m2": "uB", "m3": "uA"},
)
```

- `parse_labels({"labels": items}, T)` で、`items` の各項目 → 結果を、次のとおりにテストで確かめる（`Label` の引数の順は `message_id, label, target_user_id, target_message_id, reason`）：

| 項目 | 結果 |
|---|---|
| `{"message": "m1", "label": "question", "reason": "メンバーAが設定を尋ねた"}` | `Label("id1", "question", None, None, "{user:uA}が設定を尋ねた")` |
| `{"message": "m2", "label": "answer", "target_message": "m1", "reason": " メンバーBがメンバーAに答えた "}` | `Label("id2", "answer", None, "id1", "{user:uB}が{user:uA}に答えた")` |
| `{"message": "m3", "label": "gratitude", "target_member": "メンバーB", "reason": "礼を言った"}` | `Label("id3", "gratitude", "uB", None, "礼を言った")` |
| `{"message": "m3", "label": "answer", "target_message": "m1"}` | `Label("id3", "answer", None, None, "")`（m1 は自分の発言なので、相手は None） |
| `{"message": "m1", "label": "answer", "target_message": "m9"}` | `Label("id1", "answer", None, None, "")`（m9 は無いので、相手は None） |
| `{"message": "m3", "label": "insight", "target_member": "メンバーB", "target_message": "m1", "reason": 5}` | `Label("id3", "insight", None, None, "")`（insight は相手を持たない） |
| `{"message": "m2", "label": "livening", "reason": "メンバーABとメンバーAが笑った"}` | `Label("id2", "livening", None, None, "{user:uAB}と{user:uA}が笑った")` |
| `{"message": "m3", "label": "gratitude", "target_member": "メンバーA"}` | 捨てる（自分あて） |
| `{"message": "m3", "label": "celebration", "target_member": "メンバーZ"}` | 捨てる（会話にいない人） |
| `{"message": "m3", "label": "celebration"}` | 捨てる（相手が無い） |
| `{"message": "m9", "label": "livening"}` | 捨てる（無い発言） |
| `{"message": "m2", "label": "bogus"}` | 捨てる（語彙に無い） |
| `{"message": "m2", "label": "answer", "target_message": "m1", "reason": "2つ目"}`（2行目のあとに置く） | 捨てる（同じ発言・同じ印の2つ目） |
| `"文字列"` | 捨てる |

  上の14項目をこの順に1つの `items` にして呼ぶと、結果はちょうど上の7つの `Label` を上の順に並べたものになる。
  `reason` が `"あ" * 250` のとき、結果の `reason` は `"あ" * 200`
- `parse_response` の例：
  - `'{"labels": [], "scene": {"mood": "calm"}}'` → `([], Scene)` で、`Scene.mood` は `"calm"`
  - `'```json\n{"labels": []}\n```'` → `([], Scene)` で、`Scene.mood` は None
  - `'これは JSON ではない'`・`'[]'`・`'{"labels": "x"}'` → どれも `LabelResponseError`
- `analyze_transcripts` の例（`llm` は、渡された依頼文を記録して、決めた返事を順に返す偽物の関数）：
  - 返事の順：`"JSON ではない"`、`'{"labels": [{"message": "m1", "label": "question"}], "scene": {"topics": [{"name": "カレー", "evidence": ["m1"]}]}}'`、
    `"だめ"`、`"だめ"` で、`analyze_transcripts([T, T], llm, ("大学",))` → 呼び出しは4回。
    結果の並びは1つ（1つ目のまとまりの `([Label("id1", "question", None, None, "")], Scene)`）、失敗の数は 1。
    1回目の依頼文に `"カレー"` は無く、3回目の依頼文には `"大学、カレー"` がある
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
