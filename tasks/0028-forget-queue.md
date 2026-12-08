---
id: 0028
title: 「忘れて」の待ち行列と、サービスへの伝え方（db.py・private_state.py・purge.py・forget.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- work/neplector/private_state.py
- work/neplector/purge.py
- work/neplector/cycle.py
- work/neplector/config.py
protected_files:
- work/tests/test_forget.py
human_review: false
expected_outputs:
- work/neplector/db.py
- work/neplector/private_state.py
- work/neplector/purge.py
- work/neplector/forget.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0028-a1
attempt: 1
qwen_self_report: success
implementer_report: タスク 0028 を実装しました。db.py に forget_queue 表を追加、private_state.py に
  queue_forget を追加し add_excluded が新規除外時にキューイング、purge.py の delete_messages/delete_thread
  が削除前にキューイング、forget.py を新規作成して deliver_forgets を実装。受け入れテスト work/tests/test_forget.py
  は変更していません。
last_changed_files:
- work/neplector/forget.py
- work/neplector/db.py
- work/neplector/private_state.py
- work/neplector/purge.py
auto_check: pass
review_reason: 指示 1〜4 の通りに実装されている。db.py の forget_queue 表、private_state.py の queue_forget
  と add_excluded（新規のときだけ入れる）、purge.py の delete_messages（削除前に shared の messages か private
  の texts にある ID だけを message_ids の順で入れる）と delete_thread（threads にあるときだけ thread を入れる）、forget.py
  の deliver_forgets（BATCH 500、伝え済みの位置、失敗時は位置を進めない、min 位置までの掃除、忘れるコマンドが無ければ全消し）を確認した。test_forget.py
  は変更されておらず、各テスト（待ち行列の重複、台帳に無い ID の除外、バッチ 500・500・200、失敗後の再送、タイムアウトと起動失敗の文言、設定から外したサービス、新しく足したサービス）を読んで、実装の動きと期待値が一致することを確かめた。範囲外の変更はない。注意点は1つだけで、purge.py
  の delete_messages の重複除去は `known` が list のため、件数が多いと二次的に遅くなる（数万件規模で時間がかかりうる）。仕様違反や正しさの問題ではないので、判定には影響させない。
claude_review: pass
---
## Instructions

人が外れた・発言やスレッドが消されたときに、サービスの「忘れるコマンド」（設定の `services.forget`。タスク 0027）に、消すものの ID を伝える（ADR 0019 判断4）。
消したときに `private.db` の待ち行列に入れ、あとで（常駐が1分ごとに）各サービスに伝える。全部のサービスに伝わったら、待ち行列から消す（ID を残し続けない）。
**受け入れのテスト `work/tests/test_forget.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは上の4つのファイルだけ（`forget.py` は新しく作る）。

### 1. 待ち行列の表（db.py）

`PRIVATE_SCHEMA` の `excluded` の表の前に足す。上に `-- ` のコメントを1行：「サービスに「忘れて」と伝える待ち行列（ADR 0019 判断4）。全部のサービスに伝えたら消す」

```sql
CREATE TABLE IF NOT EXISTS forget_queue (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('user', 'message', 'thread')),
    target_id TEXT NOT NULL,
    queued_at TEXT NOT NULL
);
```

### 2. 待ち行列に入れる（private_state.py）

- 新しい関数 `queue_forget(private, kind: str, ids: list[str], now: datetime | None = None) -> None`
  - `kind` が `user`・`message`・`thread` のどれでもなければ `ValueError`
  - `ids` が空なら何もしない
  - `ids` の順に1行ずつ入れる。`target_id` は `str(id)`、`queued_at` は `(now か datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()`。`with private:` の中で
- `add_excluded`：**新しく入ったとき（`cur.rowcount > 0`）だけ**、`queue_forget(private, "user", [user_id], now)` を呼ぶ。返り値は今までどおり
  （毎時の処理が同じ人で何度も呼ぶので、すでに外れている人は入れない）

### 3. 消すときに入れる（purge.py）

`from .private_state import queue_forget` を足す。

- `delete_messages`：消す**前に**、`message_ids` のうち「`shared` の `messages` か、`private` の `texts` にあるもの」を調べ（500件ずつ）、
  `message_ids` の順（重なりは1つに）で `queue_forget(private, "message", そのリスト)` を呼ぶ。台帳にも本文にも無い ID（読んでいないチャンネルの発言など）は入れない
- `delete_thread`：`delete_messages` を呼んだあと、`threads` の行を消す**前に**、`shared` の `threads` にそのスレッドがあれば `queue_forget(private, "thread", [thread_id])`
- `purge_user` は変えない（人は `add_excluded` で入る。発言は `delete_messages` で入る）

### 4. サービスに伝える（新しいファイル forget.py）

先頭に docstring：「外れた人・消された発言とスレッドを、サービスの忘れるコマンドに伝える（ADR 0019 判断4）。」

```python
BATCH = 500

def deliver_forgets(private, services, run_command) -> list[ServiceFailure]:
```

- `ServiceFailure` は `from .cycle import ServiceFailure`。`get_state`・`set_state` は `private_state` から
- `services` のうち `service.forget` が空でないものを、並んだ順に1つずつ：
  1. 伝え済みの位置 `cursor = int(get_state(private, f"forget.{service.name}") or 0)`
  2. `SELECT seq, kind, target_id FROM forget_queue WHERE seq > ? ORDER BY seq LIMIT ?`（`cursor`, `BATCH`）。無ければ呼ばずに次へ
  3. `run_command(list(service.forget), input=json.dumps({"forget": [{"kind": kind, "id": target_id}, ...]}), text=True, timeout=service.timeout_minutes * 60)`
  4. 失敗の扱いは `cycle.run_service` と同じ文にする：`subprocess.TimeoutExpired` → `f"{service.timeout_minutes}分で終わらず止めました"`、
     ほかの例外 → `f"起動できませんでした（{type(e).__name__}: {e}）"`、`returncode` が 0 でない → `f"終了コード {returncode}"`。
     失敗は `ServiceFailure(service.name, 理由)` をリストに足し、位置は進めない（次にまた同じものを送る）
  5. 成功したら `set_state(private, f"forget.{service.name}", str(最後の seq))`
- 最後に待ち行列を片づける（`with private:`）：
  - 忘れるコマンドのあるサービスが1つも無ければ、`forget_queue` を全部消す
  - あれば、そのサービスたちの伝え済みの位置の**いちばん小さいもの**以下の `seq` を消す（設定から外したサービスの位置は数えない）
- 失敗のリストを返す（無ければ空のリスト）

### 気をつけること

- 1回の `deliver_forgets` で、1つのサービスに送るのは最大 `BATCH` 件（残りは次の回）。テストの `test_large_queues_go_in_batches_of_500`
- 呼び出し（常駐の1分ごとの仕事・ログ）は Claude がつなぐ。このタスクでは `serve.py`・`cli.py` は変えない
- テストの ID・期待している値を作り替えない。受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）
