---
id: '0024'
title: 発言の事実を台帳に書き、画像だけの投稿も数える（db.py・ledger.py・purge.py・models.py・conversation_reader.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- work/neplector/ledger.py
- work/neplector/purge.py
- work/neplector/models.py
- work/neplector/conversation_reader.py
protected_files:
- work/tests/test_ledger_facts.py
human_review: false
expected_outputs:
- work/neplector/db.py
- work/neplector/ledger.py
- work/neplector/purge.py
- work/neplector/models.py
- work/neplector/conversation_reader.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0024-a1
attempt: 1
qwen_self_report: success
implementer_report: タスク 0024 の指示どおりに、5つのファイルを変更しました。models.py に Poll.votes を追加し、db.py
  に messages の5列と6つの事実の表・索引を追加し、旧ファイルへの列追加も対応。ledger.py で counted を広げ、新しい列と事実（links/attachments/mentions/polls/poll_answers/poll_votes）を書き込み、取り込み直しで消去・再書込。purge.py
  で delete_messages・purge_user が新しい表も消去。conversation_reader.py の未読判定に AND length >
  0 を追加。受け入れテスト work/tests/test_ledger_facts.py は変更していません。
last_changed_files:
- work/neplector/models.py
- work/neplector/db.py
- work/neplector/ledger.py
- work/neplector/purge.py
- work/neplector/conversation_reader.py
auto_check: pass
review_reason: 受け入れテストと指示の大部分は満たしている。テスト（test_ledger_facts.py）は未変更で、counted の条件、リンク・添付・メンション・投票の書き込みと除外、取り込み直しでの消去、purge
  の両関数、旧ファイルへの列追加、未読判定の `AND length > 0` を確認した。ただし models.py の `_parse_poll` に、指示にない投票の読み取り処理（`answers[].votes[].user.id`
  という形を仮定）が足されている。指示は Poll に votes 欄を足すことだけで、この読み取りは範囲外。しかも Discord の発言データがその形で票を持つかは確かめられておらず、票をどこから取るかは設計判断が必要。このまま通すと、存在しない項目を読む処理が入るため、票の出どころを決めてから直すべき。
claude_review: needs_human
resolved_directly: 'Claude removed the out-of-scope vote parsing in models._parse_poll
  (Discord message objects do not carry voters; votes are fetched from the poll answers
  API in the collector). Rest reviewed: matches the spec.'
---
## Instructions

タスク 0023 で `Message` に足した事実（リンク・添付の種類・メンション・投票・ピン留め・スタンプ・転送・編集の日時）を、`shared.db` に書く。
あわせて「数える発言」（`counted`）を、画像だけの投稿などにも広げる（`docs/decisions/0014-more-facts.md`・`docs/decisions/0019-facts-before-backfill.md` 判断2・3）。
**受け入れのテスト `work/tests/test_ledger_facts.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは上の5つのファイルだけ。標準ライブラリだけを使う。

### 1. `models.py`

`Poll` の最後に `votes: tuple[tuple[int, str], ...] = ()`（選択肢の番号と、入れた人の ID の組）を足す。

### 2. `db.py`

**`messages` の表の最後に、列を5つ足す**：`type INTEGER NOT NULL DEFAULT 0`、`edited_at TEXT`、`pinned INTEGER NOT NULL DEFAULT 0`、
`sticker INTEGER NOT NULL DEFAULT 0`、`forwarded INTEGER NOT NULL DEFAULT 0`。

**古いファイル**：`open_shared` の、古いファイルを直すところ（`if file.exists():` の中）で、`messages` の表があり（`PRAGMA table_info(messages)` が空でない）、
5つの列のうち無いものがあれば、`ALTER TABLE messages ADD COLUMN 名前 型` で足す（型と既定値は上と同じ）。

**表を6つ足す**（`SHARED_SCHEMA` の `reactions` の索引の後。それぞれ1行の SQL のコメントで何の表かを書く）：

| 表 | 列 | 主キー |
|---|---|---|
| `links` | `message_id TEXT NOT NULL, url TEXT NOT NULL, domain TEXT NOT NULL` | `(message_id, url)` |
| `attachments` | `message_id TEXT NOT NULL, kind TEXT NOT NULL, count INTEGER NOT NULL` | `(message_id, kind)` |
| `mentions` | `message_id TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL` | `(message_id, kind, target_id)` |
| `polls` | `message_id TEXT PRIMARY KEY, question TEXT NOT NULL, expires_at TEXT, multiselect INTEGER NOT NULL` | `message_id` |
| `poll_answers` | `message_id TEXT NOT NULL, answer_id INTEGER NOT NULL, text TEXT NOT NULL` | `(message_id, answer_id)` |
| `poll_votes` | `message_id TEXT NOT NULL, answer_id INTEGER NOT NULL, user_id TEXT NOT NULL` | `(message_id, answer_id, user_id)` |

索引：`mentions (kind, target_id)` に `mentions_target`、`poll_votes (user_id)` に `poll_votes_user`。

### 3. `ledger.py`（`save_threads` の `shared` の側）

**`counted`** を「bot でない、かつ種類が 0 か 19、かつ（本文が空白だけでない、または添付がある（`has_attachments`）、またはスタンプ（`sticker`）、または転送（`forwarded`））」にする。
`private` の本文（`texts`）に書く条件は変えない（本文のある人の発言だけ）。

**発言の行**：INSERT と ON CONFLICT の UPDATE の両方で、新しい5つの列も書く。`type` ＝ `message.type`、`edited_at` ＝ `_iso(message.edited_at)`（None なら NULL）、
`pinned`・`sticker`・`forwarded` は 0/1。

**事実の行**：発言ごとに、まず6つの表（`links`・`attachments`・`mentions`・`polls`・`poll_answers`・`poll_votes`）からその発言の行を消し、書き直す
（取り込み直しで、編集で消えたリンク・投票などが残らないように）：

- `links`：`message.links` の URL ごとに1行。`domain` ＝ `urllib.parse.urlsplit(url).hostname` を小文字にし（無ければ空文字）、先頭が `www.` なら取り除く
- `attachments`：`message.attachment_kinds` を種類ごとに数え、種類ごとに1行（`count` はその数）
- `mentions`：`message.mentions` の組ごとに1行（`INSERT OR IGNORE`）。ただし、`kind` が `"user"` で、`target_id` が `excluded` に入っているものは書かない
- `polls`・`poll_answers`・`poll_votes`：`message.poll` があるときだけ。`polls` ＝ 問い・締め切り（`_iso`、None なら NULL）・`multiselect`（0/1）。
  `poll_answers` ＝ 選択肢ごと。`poll_votes` ＝ `poll.votes` の組ごと（`INSERT OR IGNORE`）。ただし、`excluded` の人の票は書かない

### 4. `purge.py`

- `delete_messages`：`shared` の側で、`reaction_times` と同じように、6つの表からもその発言の行を消す
- `purge_user`：`shared` の側で、`mentions` の `kind = 'user' AND target_id = その人` の行と、`poll_votes` のその人の行を消す

### 5. `conversation_reader.py`

「まだ読んでいない発言のいちばん古い時刻」を探す SQL（`SELECT thread_id, created_at FROM messages WHERE counted = 1`）に `AND length > 0` を足す。
画像だけの投稿は数えるが、本文が無いので AI は読まない。足さないと、画像だけの投稿がいつまでも「まだ読んでいない」に残り、毎回そこから読み込むことになる。

### 気をつけること

- テストの ID・文字列を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
