---
id: '0026'
title: スレッドの題名が変わったら、台帳の題名も直す（gateway_events.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/gateway_events.py
protected_files:
- work/tests/test_thread_update.py
human_review: false
expected_outputs:
- work/neplector/gateway_events.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0026-a1
attempt: 1
qwen_self_report: success
implementer_report: 'handle_event に THREAD_UPDATE の分岐を VOICE_STATE_UPDATE の前に追加した。guild_id
  が違う・name が無い・owner_id が excluded に含まれる場合は何もしない。それ以外は with shared: の中で UPDATE threads
  SET title を実行し、他の列は変えず、行がなければ何も起きない。受け入れテスト work/tests/test_thread_update.py は変更していない。'
last_changed_files:
- work/neplector/gateway_events.py
auto_check: pass
review_reason: work/neplector/gateway_events.py の THREAD_UPDATE 分岐は指示どおり。他サーバー・題名なし・excluded
  の所有者は何もせず返り、UPDATE は題名だけを str() で揃えた ID に対して行い、台帳に無い行は足さない。受け入れテスト work/tests/test_thread_update.py（改名・数の
  ID・他サーバー/未登録/題名なしの無視・excluded 所有者で題名を空のままにする）の4ケースを、読んだ限りで満たしている。テストは変更されておらず、差分は
  gateway_events.py のみ。serve.py の KINDS は指示どおり変更していない。
claude_review: pass
---
## Instructions

スレッドの題名は、取り込みのときにしか台帳（`shared.db` の `threads`）に入らない。古いスレッドの題名が変わっても、台帳は古い題名のままになる。
Discord の知らせ `THREAD_UPDATE`（スレッドが変わった）を受けたら、台帳の題名を直す。
**受け入れのテスト `work/tests/test_thread_update.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `gateway_events.py` だけ。

### すること

`handle_event` に、`kind == "THREAD_UPDATE"` の場合を足す（`VOICE_STATE_UPDATE` の場合の前に置く）。知らせの中身 `data` は
`{"id": スレッドの ID, "guild_id": ..., "owner_id": 立てた人の ID, "name": 新しい題名, ...}`。

1. 次のどれかなら、何もしないで返る
   - `str(data.get("guild_id"))` が `guild_id` と違う（ほかのサーバー）
   - `data.get("name")` が無いか空
   - `str(data.get("owner_id"))` が `excluded` に入っている（外れた人のスレッドの題名は、台帳に入れない。ADR 0004）
2. `shared` で `UPDATE threads SET title = ? WHERE thread_id = ?`（題名 `data["name"]`、ID は `str(data["id"])`）。`with shared:` の中で行う
3. 題名のほかの列（`channel_id`・`owner_id`・`tags` など）は変えない。台帳に無いスレッドの行は足さない（UPDATE なので、無ければ何も起きない）

### 気をつけること

- ID は数で来ることもあるので、`str()` でそろえる（テストの `test_ids_may_be_numbers`）
- `serve.py` の、受け取る知らせの一覧（`KINDS`）に `THREAD_UPDATE` を足すのは Claude がする。このタスクでは変えない
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）
