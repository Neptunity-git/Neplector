---
id: 0019
title: ボイスチャンネルの出入りを記録する（voice.py を新しく作り、db.py に表、purge.py に1行を足す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- work/neplector/purge.py
- work/neplector/events.py
protected_files:
- work/tests/test_voice.py
human_review: false
expected_outputs:
- work/neplector/voice.py
- work/neplector/db.py
- work/neplector/purge.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0019-a2
attempt: 2
qwen_self_report: success
implementer_report: 前回の失敗は実装の誤りです。voice_resync の2番目のループ（present の人を足す処理）で、閉じる前の open_rows（閉じる前の「居る途中」の集合）を参照していました。そのため、u3
  の v1 の行を閉じた直後に、u3 はまだ open_users に含まれると誤判定され、u3 の v2 の行が足されませんでした。修正は、閉じる処理の後に再度
  ended_at IS NULL の行を再取得して open_users を作り直すことです。これにより、閉じられた行は「居る途中」から外れ、present に居て居る途中の行が無い人（u3・u4）が正しく足されます。テストの期待値は変えていません。
last_changed_files:
- work/neplector/voice.py
- work/neplector/db.py
- work/neplector/purge.py
auto_check: pass
retry_count: 1
review_reason: test_voice.py の全11テストを voice.py・db.py・purge.py の現在のコードに当てて手で追った。join/leave、同じチャンネル、タスク間の移動、記録しないチャンネル、除外、UTC
  変換、再接続時の突き合わせ（u1〜u5・u9 の全期待値）、生きている印が無いとき、開始より前に閉じない、閉じた行の保護、purge の全てが期待値と一致した。resync
  の2番目のループは閉じた後に open_users を取り直しているので、報告にあった不具合は直っている。db.py のスキーマ、purge.py の DELETE、voice.py
  の2関数の仕様（with shared、UTC の isoformat、step の順序）も指示どおり。差分は指定の3ファイル（新規の voice.py を含む）だけで、テストは変えていない。標準ライブラリのみを使用。テストの実行結果は実装担当の報告によるもので、私は再実行していない（この環境ではシェルが使えない）。
claude_review: pass
---
## Instructions

ボイスチャンネルに「誰が・どのチャンネルに・いつからいつまで居たか」を `shared.db` の `voice_sessions` に記録する（ADR 0014、`docs/design/serve.md` の3）。
**受け入れのテスト `work/tests/test_voice.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `voice.py`（新しく作る）・`db.py`・`purge.py` の3つだけ。標準ライブラリだけを使う。
書き方（`with shared:` で書く、時刻は UTC の ISO 形式の文字列）は `events.py` に合わせる。

### 1. `db.py`：表を足す

`SHARED_SCHEMA` の `CREATE TABLE IF NOT EXISTS scheduled_events (` の直前に、次を足す：

```sql
CREATE TABLE IF NOT EXISTS voice_sessions (
    user_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    cut INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, started_at)
);

```

### 2. `purge.py`：外れた人の記録を消す

`purge_user` の `shared.execute("DELETE FROM event_interests WHERE user_id = ?", (user_id,))` の直前に、
`shared.execute("DELETE FROM voice_sessions WHERE user_id = ?", (user_id,))` を足す。

### 3. `voice.py`：2つの関数

先頭に説明文（「ボイスチャンネルの出入りの記録（ADR 0014）。音声は聞かない。記録するのは設定で選んだチャンネルだけ。bot と外れた人は呼ぶ側で除く／excluded で除く」の趣旨）。
時刻は `at.astimezone(timezone.utc).isoformat()` で文字列にする。「居る途中の行」＝ その人の `ended_at IS NULL` の行（1人に高々1つ）。

```python
def voice_update(shared: sqlite3.Connection, user_id: str, channel_id: str | None, at: datetime,
                 tracked: set[str], excluded: set[str]) -> None:
    """Discord の知らせ（VOICE_STATE_UPDATE）1つを記録する。channel_id：今居るチャンネル（出たときは None）。at：知らせを受けた時刻。"""
```

1. `user_id` が `excluded` に入っていたら、何もしない
2. 居る途中の行があり、そのチャンネルが `channel_id` と同じなら、何もしない（ミュートなどの変化）
3. 居る途中の行があれば（チャンネルが違う・出た）、`ended_at` に `at` を入れて閉じる（`cut` は 0 のまま）
4. `channel_id` が `tracked` に入っていれば、`(user_id, channel_id, at, NULL, 0)` の行を足す（記録しないチャンネルは足さない）

```python
def voice_resync(shared: sqlite3.Connection, present: dict[str, str], at: datetime, last_alive: datetime | None,
                 tracked: set[str], excluded: set[str]) -> None:
    """Discord につないだとき、今ボイスに居る人（present：人の ID → チャンネルの ID）と記録を突き合わせる。
    last_alive：bot が最後に生きていた時刻（無ければ None）。"""
```

1. 居る途中の行を全部見る。`present.get(その人)` がその行のチャンネルと同じなら、そのまま。違えば（居ない・別のチャンネル）閉じる：
   `ended_at` ＝ `last_alive`（None なら `at`）の文字列。ただし `started_at` より前になるなら `started_at`。`cut = 1`（いつ出たかは分からない印）
2. `present` の人のうち、`excluded` に入っておらず、チャンネルが `tracked` に入っていて、居る途中の行が無い人に、`(人, チャンネル, at, NULL, 0)` の行を足す

### 気をつけること

- テストの ID・時刻を作り替えない。テストを読んで、期待している値をそのまま確かめる
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
