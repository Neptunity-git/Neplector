---
id: '0015'
title: 版2の印の返事を確かめる（labeling.py を直す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/labeling.py
- work/neplector/reading.py
- work/neplector/labeling_prompt.py
- work/neplector/scene.py
- work/neplector/transcript.py
protected_files:
- work/tests/test_labeling.py
- work/tests/test_labeling_prompt.py
- work/tests/test_window_reader.py
- work/tests/test_cycle.py
human_review: false
expected_outputs:
- work/neplector/labeling.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
attempt: 2
qwen_self_report: failure
implementer_report: 前回の失敗は実装の誤りだった。必須の相手（member・message）で、target_member/target_message
  が書かれていない・会話に無い場合も捨てるように修正した。test_window_reader の失敗（readings の prompt_version が '2'
  になる件）は window_reader.py の問題で、本タスクの指示では window_reader.py を直す対象ではないため、今回は labeling.py
  の修正のみを行った。
branch: task/0015-a2
last_changed_files:
- work/neplector/labeling.py
auto_check: fail
retry_count: 2
resolved_directly: Qwen の2回目のコード（task/0015-a2 の labeling.py）をそのまま main に取り込んだ（コミット
  e0a9628）。2回の失敗はどちらも Claude の受け入れテストの誤り（1回目：相手の発言が本人と同じ人、2回目：test_window_reader に指示の版
  1 が残っていた）。Qwen は2回目で、テストの外の原因を正しく指摘していた
---
## Instructions

AI の読み取りの印を、版2（ADR 0016。「何が起きたか」の20種類）に切り替えた。印の一覧 `reading.LABELS`・相手の決まり `reading.TARGETS`・依頼文 `labeling_prompt.py` は
Claude が書いてある。それに合わせて、AI の返事を確かめる `work/neplector/labeling.py` を直す。
**受け入れのテスト `work/tests/test_labeling.py`（ほかの3つも）は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `labeling.py` だけ。標準ライブラリだけを使う。

返事の形が変わった：`{"labels": [...], "topics": [{"name": ..., "evidence": [...]}]}`（`scene`・`mood`・`events` は無くなった）。

**`readable`**：印を付けてよい発言の、**実際のメッセージ ID**（`id3` など。`m3` ではない）の集合。None なら、その会話の全部の発言。
それより前の発言（文脈）は、AI が流れを知るための参考で、印も話題の根拠も付けない。

### 1. `parse_labels(data, transcript, readable=None) -> list[Label]`

今の形をもとに、相手の確かめ方を `reading.TARGETS` で決める。`data["labels"]` の項目を順に見て：

- dict でない・`label` が `LABELS` に無い・`message` が `transcript.local_to_message` に無い → 捨てる
- `readable` が None でなく、その発言の実際の ID が `readable` に無い → 捨てる
- 同じ（実際の発言 ID, 印）が2つ目なら捨てる（最初のものを残す）
- 相手（`TARGETS.get(label)`）：
  - `"member"`：`target_member` が `transcript.pseudonym_to_user` にあり、その人が発言した本人でなければ `target_user_id` にする。そうでなければ**捨てる**
  - `"member_optional"`：上と同じ確かめ方。だめなら `target_user_id = None` で**印は残す**
  - `"message"`：`target_message` が `transcript.local_to_message` にあり、その発言の投稿者（`local_to_author`）が発言した本人と違えば
    `target_message_id` にする（文脈の発言でもよい）。そうでなければ**捨てる**
  - `"message_optional"`：上と同じ確かめ方。だめなら `target_message_id = None` で**印は残す**
  - `TARGETS` に無い印：相手の項目があっても無視する（両方 None）
- `reason` は今の `_clean_reason` で整える

### 2. `parse_response(response, transcript, readable=None) -> tuple[list[Label], Scene]`

- コードブロックを外し、JSON として読む。読めない・dict でない・`labels` が配列でない → `LabelResponseError`（今と同じ）
- 印は1の `parse_labels(data, transcript, readable)`
- 話題：`scene.parse_scene({"topics": data.get("topics")}, transcript)` で読み、`scene.limit_scene` で `readable` の発言だけに絞る
  （`readable` が None なら絞らない）。空気（`mood`）は None、出来事は空のまま
- 返す `Scene` の `message_ids` は、`readable` があれば、transcript の発言（`local_to_message` の並び）のうち `readable` に入っているものだけ

### 3. `analyze_transcripts(transcripts, llm, known_topics=(), readable=None) -> tuple[list[tuple[list[Label], Scene]], int]`

- transcript ごとに：`readable` が None でなければ、その transcript の発言のうち `readable` に入っているものの番号（`m3` など）を集める。
  1つも無ければ、その transcript は**飛ばす**（AI を呼ばない。結果にも失敗にも数えない）
- 依頼文は `build_prompt(transcript, tuple(known), first_message)`。`first_message` は、集めた番号のうち、数がいちばん小さいもの（`m3` と `m10` なら `m3`。
  数として比べる）。`readable` が None なら `first_message = None`
- 2回まで試す（今と同じ）。読めたら結果に足し、新しい話題の名前を `known` の後ろに足す（今と同じ）。2回とも読めなければ失敗を1つ数える

### 1回目の試行について

1回目の失敗（`test_message_targets_are_required_for_agree_and_disagree`）は、**テストの誤り**だった（相手の発言 m2 が、発言した本人 m4 と同じ人だった）。
Claude がテストを直した（m3 → m2 に変えた）。1回目のコードの考え方はほぼ正しいが、次の点を直すこと：
`"member"`・`"message"`（必須）の印で、`target_member`・`target_message` が**書かれていない・会話に無い**ときも、捨てる（今は残してしまう）。

### 気をつけること

- テストの ID・名前・返事を作り替えない。テストを読んで、期待している値をそのまま確かめる
- `reading.py`・`labeling_prompt.py`・`scene.py` は変えない
