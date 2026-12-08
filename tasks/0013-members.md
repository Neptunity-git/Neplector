---
id: '0013'
title: メンバーとロールの記録（members.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- docs/design/data-model.md
- docs/decisions/0014-more-facts.md
protected_files:
- work/tests/test_members.py
human_review: false
expected_outputs:
- work/neplector/members.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0013-a1
attempt: 1
qwen_self_report: success
implementer_report: work/neplector/members.py を新規作成した。受け入れテスト work/tests/test_members.py
  は変更していない。実装は指示の手順（ロールの upsert と active 化、名簿の upsert、記録対象の判定、membership_snapshots
  / role_snapshots の差分記録）に従い、標準ライブラリのみを使用している。
last_changed_files:
- work/neplector/members.py
auto_check: pass
review_reason: work/neplector/members.py の実装は指示の手順 1〜6 に沿っている。受け入れテスト test_members.py
  の7ケースを、テストの架空データで1つずつ手で追い、期待値と一致することを確かめた（初回記録、変化なしで記録しない、ロール・メンバーの変化、不明なロール ID
  の無視、最初の発言は早い方を残す、対象が0人なら記録しない）。書き込みは1つの `with shared:` の中で行われ、表の列も db.py の定義と合っている。標準ライブラリのみを使用し、差分は
  members.py の新規作成だけ。テストの変更は確認していないが、報告と差分の範囲からは変えていないと判断した。
claude_review: pass
---
## Instructions

Discord から取ったサーバーのメンバーとロールの一覧を、`shared.db` の名簿（`members`・`roles`・`membership_snapshots`・`role_snapshots`）に書く関数を、
新しいファイル `work/neplector/members.py` に書く。
**受け入れのテスト `work/tests/test_members.py` は Claude が書いてある。このテストは変えない**（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。
**ほかのファイルは変更しない**（表は `db.py` にもうある）。標準ライブラリだけを使う。Discord には触れない（一覧は引数で受け取る）。

ファイルの先頭の説明文：`"""メンバーとロールの記録：Discord のサーバーのメンバーとロールの一覧を、shared.db の名簿に書く（ADR 0014）。"""`

### 1. `MemberChanges`（`@dataclass(frozen=True)`）

```python
@dataclass(frozen=True)
class MemberChanges:
    members: int                 # 記録の対象の人数（bot と除外した人を除く）
    roles: int                   # 今あるロールの数（@everyone を除く。roles の active = 1 の数）
    membership_recorded: bool    # membership_snapshots に新しく記録したか
    roles_recorded: bool         # role_snapshots に新しく記録したか
```

### 2. `record_members(shared, members, roles, guild_id, excluded, now) -> MemberChanges`

引数：`shared`（sqlite3.Connection）、`members`（list[dict]。Discord のサーバーのメンバーの形）、`roles`（list[dict]。Discord のロールの形）、
`guild_id`（str）、`excluded`（set[str]。除外した人の ID）、`now`（datetime。UTC）。
書き込みは全部、1つの `with shared:` の中で行う。日時の文字列は `now.astimezone(timezone.utc).isoformat()` の形（例 `2026-10-30T12:00:00+00:00`）。

メンバーの dict の形（テストの `member()` 関数を見る）：
`{"user": {"id", "username", "global_name", "avatar", "bot"}, "nick", "avatar", "joined_at", "roles": [ロールの ID]}`。
`global_name`・`nick`・`avatar`（どちらも）は None のことがある。

**手順**：

1. **ロール**：`roles` のうち、`id` が `guild_id` と同じもの（@everyone）を除いたものを、`roles` 表に書く（`INSERT ... ON CONFLICT(role_id) DO UPDATE`：
   name・position を今のものに、active = 1）。表にあって、今回の一覧に無いロールは `active = 0` にする（行は消さない。name・position はそのまま）
2. **名簿**：除外した人（`excluded`）を除いた全員（bot も含む）を、`members` 表に書く（`ON CONFLICT(user_id) DO UPDATE`）：
   - `display_name`：`nick` → `user.global_name` → `user.username` の順で、最初に空でないもの
   - `avatar_url`：メンバーの `avatar`（サーバー用のアイコン）があれば `https://cdn.discordapp.com/guilds/{guild_id}/users/{user_id}/avatars/{hash}.png`、
     無くて `user.avatar` があれば `https://cdn.discordapp.com/avatars/{user_id}/{hash}.png`、どちらも無ければ None
   - `is_bot`：`user.bot` が真なら 1、それ以外は 0
   - `joined_at`：`datetime.fromisoformat(joined_at).astimezone(timezone.utc).isoformat()`。無ければ None
   - `first_message_at`：`SELECT MIN(created_at) FROM messages WHERE author_id = ? AND counted = 1` と、表の今の値のうち、早いほう（片方が None ならもう片方。両方 None なら None）
   - 今回の一覧に無い人（抜けた人）の行は消さない
3. **記録の対象の人**：bot（`user.bot` が真）と除外した人を除いた人の ID の集合。空なら、4・5 をせずに返す（両方 False）
4. **メンバーの記録**：`membership_snapshots` のいちばん新しい `recorded_at` の行の `user_id` の集合と、3の集合が違えば（記録が無いときも）、
   3の全員を `(now, user_id)` で書く
5. **ロールの記録**：3の人それぞれの `roles` のうち、1で `roles` 表に書いた ID（今あるロール）だけを使って、`(user_id, role_id)` の組の集合を作る。
   `role_snapshots` のいちばん新しい `recorded_at` の行の組の集合と違えば（記録が無いときも）、全部の組を `(now, user_id, role_id)` で書く。組が空なら書かない
6. `MemberChanges` を返す

### 気をつけること

- テストのメンバーの名前・ID・日時を作り替えない。テストを読んで、期待している値をそのまま確かめる
- SQL の文字列を複数行で書くときは、`"""` を使う
