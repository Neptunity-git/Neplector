---
id: '0021'
title: Discord の知らせを振り分けて記録する（gateway_events.py を新しく作り、purge.py の delete_thread に1つ足す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/voice.py
- work/neplector/events.py
- work/neplector/purge.py
protected_files:
- work/tests/test_gateway_events.py
human_review: false
expected_outputs:
- work/neplector/gateway_events.py
- work/neplector/purge.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0021-a1
attempt: 1
qwen_self_report: success
implementer_report: purge.py の delete_thread に read_cursors の削除を追加し、gateway_events.py
  を新規作成した。受け入れテスト work/tests/test_gateway_events.py は変更していない。
last_changed_files:
- work/neplector/gateway_events.py
- work/neplector/purge.py
auto_check: pass
review_reason: gateway_events.py の振り分けは仕様表と一致している（サーバー判定、bot・除外の扱い、GUILD_CREATE の
  voice_resync と record_events、イベント削除時の status 4 化と興味の保持、USER_ADD/REMOVE の存在確認と interested
  の数え直し）。purge.py は delete_thread の最後に read_cursors の削除を足しただけで、指示どおり。受け入れテスト work/tests/test_gateway_events.py
  は変更されていない。テストの期待値（ID・時刻・cut フラグ・件数）を voice.py・events.py の実装と照らすと、各ケースが通る。シェルが使えず実行はしていないので、判定は読んでの照合による。標準ライブラリのみ使用、範囲外の変更なし。
claude_review: pass
---
## Instructions

常駐の bot が Discord から受けた知らせ（ゲートウェイの dispatch）を、種類ごとに記録の関数へ振り分ける（`docs/design/serve.md` の1・3）。
**受け入れのテスト `work/tests/test_gateway_events.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `gateway_events.py`（新しく作る）・`purge.py` の2つだけ。標準ライブラリだけを使う。

### 1. `purge.py`：スレッドを消したら、読んだ位置も忘れる

`delete_thread` の最後（`DELETE FROM threads` の `with shared:` の後）に、`private` の `read_cursors` からそのスレッドの行を消す処理を足す
（`with private:` で `DELETE FROM read_cursors WHERE thread_id = ?`）。

### 2. `gateway_events.py`：1つの関数

先頭に説明文（「Discord の知らせ（ゲートウェイの dispatch）を、種類ごとに記録の関数へ振り分ける。知らない種類と、ほかのサーバーの知らせは無視する」の趣旨）。

```python
def handle_event(private: sqlite3.Connection, shared: sqlite3.Connection, kind: str, data: dict, received_at: datetime, *,
                 guild_id: str, tracked: set[str], excluded: set[str], last_alive: datetime | None,
                 event_users: Callable[[str], list[dict]]) -> None:
    """kind：知らせの種類（"t"）。data：中身（"d"）。received_at：受けた時刻。tracked：記録するボイスチャンネル。
    excluded：外れた人。last_alive：bot が最後に生きていた時刻。event_users：イベントの ID → 「興味あり」の人（Discord に問い合わせる関数）。"""
```

ID はすべて `str(...)` にして扱う。「bot の人」＝ `shared` の `members` で `is_bot = 1` の人。

| kind | サーバーの確かめ方 | すること |
|---|---|---|
| `GUILD_CREATE` | `data["id"]` が `guild_id` | ① `data.get("voice_states", [])` のうち `channel_id` があるものから `present`（人 → チャンネル）を作り、`voice_resync(shared, present, received_at, last_alive, tracked, excluded と bot の人を合わせた集合)`。② `events = data.get("guild_scheduled_events", [])` を `record_events(shared, events, {イベントの ID: event_users(イベントの ID)}, excluded)` |
| `MESSAGE_DELETE` | `data.get("guild_id")` が `guild_id`（以下同じ） | `delete_messages(private, shared, [data["id"]])` |
| `MESSAGE_DELETE_BULK` | 同上 | `delete_messages(private, shared, data["ids"] の全部)` |
| `THREAD_DELETE` | 同上 | `delete_thread(private, shared, data["id"])` |
| `VOICE_STATE_UPDATE` | 同上 | 人 ＝ `data["user_id"]`。`data["member"]["user"]["bot"]` が真（無いキーは空として扱う）か、bot の人なら何もしない。それ以外は `voice_update(shared, 人, data.get("channel_id"), received_at, tracked, excluded)` |
| `GUILD_SCHEDULED_EVENT_CREATE`・`_UPDATE` | 同上 | `record_events(shared, [data], {data の ID: event_users(data の ID)}, excluded)` |
| `GUILD_SCHEDULED_EVENT_DELETE` | 同上 | 消されたイベントは Discord に問い合わせられないので、`event_users` は呼ばない。`data` の写しを作り、`status` が 1 か 2 なら 4（取りやめ）にする。今 `event_interests` にある人を `[{"user": {"id": 人}}, ...]` にして、`record_events(shared, [写し], {ID: その一覧}, excluded)` |
| `GUILD_SCHEDULED_EVENT_USER_ADD`・`_REMOVE` | 同上 | イベント ＝ `data["guild_scheduled_event_id"]`、人 ＝ `data["user_id"]`。人が `excluded` に入っているか、`scheduled_events` にそのイベントの行が無ければ何もしない。ADD は `INSERT OR IGNORE INTO event_interests`、REMOVE はその行を消す。どちらも、そのイベントの `interested` を `event_interests` の行の数に数え直す（`with shared:` の中で） |
| それ以外 | — | 何もしない |

### 気をつけること

- テストの ID・時刻を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
