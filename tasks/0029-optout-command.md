---
id: 0029
title: /neplector optout・optin の返事を作る（commands.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/private_state.py
- work/neplector/purge.py
protected_files:
- work/tests/test_commands.py
human_review: false
expected_outputs:
- work/neplector/commands.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0029-a1
attempt: 1
qwen_self_report: success
implementer_report: work/neplector/commands.py を作成した。受け入れのテスト work/tests/test_commands.py
  は変更していない。
last_changed_files:
- work/neplector/commands.py
auto_check: pass
review_reason: commands.py は指示どおり。import・COMMAND・返事の文8種（OPTED_OUT など）の文字列が仕様と一字ずつ一致し、handle_command
  の判定順（type/name → guild → user_id/sub → source 参照 → optout/optin 分岐）も仕様どおり。add_excluded
  が 'user' の忘れ待ち行列を入れる（private_state.py:21）ので queue_forget の直接呼び出しは不要で、purge_user
  も仕様どおり呼ばれている。受け入れテスト work/tests/test_commands.py の期待値（ID・source・queue・返事の文・消した記録が戻らないこと）と実装の挙動は読み合わせで一致。テストは変更されていない。ただし
  Bash が使えず、テストの実行は再現していない（実装担当の報告では 414 件 OK）。
claude_review: pass
---
## Instructions

メンバーが Discord のスラッシュコマンド `/neplector optout`（記録から外れる）・`/neplector optin`（戻る）を打ったときの、
処理と返事の文を作る（ADR 0004 判断2・0011 判断2）。Discord への送り返し・登録・常駐へのつなぎは Claude が行う。このタスクでは作らない。
**受け入れのテスト `work/tests/test_commands.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。作るのは新しいファイル `work/neplector/commands.py` だけ。

### 1. ファイルの先頭

docstring：「スラッシュコマンド `/neplector optout`（記録から外れる）・`optin`（戻る）。ADR 0004 判断2・0011 判断2。
外れる・戻るのは、コマンドを打った本人だけ（本人の ID は Discord が付ける。引数で人は指定できない）。運営者が外した人は、コマンドでは戻れない。」

```python
from __future__ import annotations

import sqlite3
from datetime import datetime

from .private_state import add_excluded, remove_excluded
from .purge import purge_user
```

### 2. 登録するコマンド

```python
COMMAND = {
    "name": "neplector",
    "description": "Neplector（このサーバーの会話の記録）",
    "type": 1,
    "options": [
        {"type": 1, "name": "optout", "description": "自分の発言を、記録と AI の読み取りから外す（これまでの分も消す）"},
        {"type": 1, "name": "optin", "description": "記録に戻る"},
    ],
}
```

### 3. 返事の文（この文字列をそのまま使う）

```python
OPTED_OUT = ("✅ 外しました。これからのあなたの発言は記録せず、AI にも渡しません。\n"
             "これまでの記録（発言・AI の読み取り・リアクションなど）も消しました。このサーバーのサービスが自分で持っている分も、まもなく消えます。\n"
             "戻りたくなったら `/neplector optin` です。")
ALREADY_OUT = "すでに外れています。戻るときは `/neplector optin` です。"
ADMIN_OUT = "すでに外れています（運営者の設定です）。"
OPTED_IN = ("✅ 戻しました。これからの発言を、また記録します。"
            "外れていたあいだに消した記録は戻りません（戻る前の7日ほどの発言は、記録に戻ることがあります）。")
NOT_OUT = "外れていません。外れるときは `/neplector optout` です。"
ADMIN_NO_RETURN = "運営者の設定で外れているため、このコマンドでは戻れません。運営者に伝えてください。"
HOW_TO = "使い方：`/neplector optout`（記録から外れる）、`/neplector optin`（記録に戻る）"
WRONG_GUILD = "このコマンドは、Neplector が動いているサーバーの中で使ってください。"
```

### 4. 関数

```python
def handle_command(interaction: dict, guild_id: str, private: sqlite3.Connection, shared: sqlite3.Connection,
                   now: datetime) -> str | None:
```

docstring：「`/neplector` のコマンドなら、処理して返事の文を返す。ほかのもの（ほかのコマンド・ボタンなど）なら None（何もしない）。」

`interaction` は Discord から届く INTERACTION_CREATE の中身（dict）。上から順に：

1. `data = interaction.get("data") or {}`。`interaction.get("type") != 2` か `data.get("name") != COMMAND["name"]` なら `None`
   （同じ bot で、ほかのプログラムのコマンドも届くので、答えない）
2. `str(interaction.get("guild_id")) != guild_id` なら `WRONG_GUILD`
3. 本人の ID：`user = (interaction.get("member") or {}).get("user") or interaction.get("user") or {}`、`user_id = str(user.get("id") or "")`。
   サブコマンド：`sub = (data.get("options") or [{}])[0].get("name")`。`user_id` が空か、`sub` が `"optout"`・`"optin"` のどちらでもなければ `HOW_TO`
4. `private` の `excluded` から、その人の `source` を引く（`SELECT source FROM excluded WHERE user_id = ?`。無ければ None）
5. `optout`：
   - すでにいて `source` が `"command"` → `ALREADY_OUT`。`"command"` 以外（運営者の設定・削除されたアカウント）→ `ADMIN_OUT`。どちらも何も変えない
   - いなければ `add_excluded(private, user_id, "command", now)`、続けて `purge_user(private, shared, user_id)`（その場で記録を消す）→ `OPTED_OUT`
6. `optin`：
   - いない → `NOT_OUT`
   - `source` が `"command"` 以外 → `ADMIN_NO_RETURN`（何も変えない）
   - `"command"` → `remove_excluded(private, user_id)` → `OPTED_IN`

### 気をつけること

- ログは書かない（誰が外れたかを残さない）。print もしない
- `add_excluded` が「忘れて」の待ち行列にも入れるので、自分で `queue_forget` は呼ばない
- テストの ID・期待している値を作り替えない。受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）
