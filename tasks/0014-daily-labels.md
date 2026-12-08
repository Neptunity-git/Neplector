---
id: '0014'
title: 日ごとの集計の印の数を、別の表 daily_labels に分ける（db.py・daily_stats.py・purge.py を直す）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/db.py
- work/neplector/daily_stats.py
- work/neplector/purge.py
protected_files:
- work/tests/test_daily_stats.py
- work/tests/test_db.py
- work/tests/test_purge_user.py
human_review: false
expected_outputs:
- work/neplector/db.py
- work/neplector/daily_stats.py
- work/neplector/purge.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0014-a1
attempt: 1
qwen_self_report: success
implementer_report: タスク 0014 を実装した。db.py の SHARED_SCHEMA から印の7列を削除し daily_labels 表を追加、open_shared
  で古い daily_stats（question 列あり）を検出して作り直す処理を追加。daily_stats.py から LABELS の import を削除し、印の集計を
  daily_labels への書き込みに変更（current_labels と messages を結合して日・人・印ごとに集計、0 の行は書かない、days
  の扱いも daily_stats と同じ）。purge.py に daily_labels の DELETE を追加。受け入れテスト3ファイルは変更していない。
last_changed_files:
- work/neplector/daily_stats.py
- work/neplector/db.py
- work/neplector/purge.py
auto_check: pass
review_reason: 指示どおり db.py・daily_stats.py・purge.py の3ファイルだけが変わっている。daily_stats の印は
  current_labels と messages をつないで（日・人・印）ごとに数え、daily_labels に書く。days の扱いは daily_stats
  と同じ。open_shared は古い daily_stats（question 列あり）を検出して作り直す。purge_user は daily_labels
  の DELETE を1行足しただけ。テスト3ファイルは未変更で、test_daily_stats の期待値（全件・days 指定・印の差し替え・新しい印名 new_kind）と
  test_db・test_purge_user の期待値は、読んだ範囲で実装と一致する。実装の 0 行スキップは到達しない分岐だが害はない。注：この環境では Bash
  が使えず、テストの再実行はできていない。判定は差分とテストの読み合わせによる（報告の 264 件合格は実装担当の出力）。
claude_review: pass
---
## Instructions

印の種類が変わっても表の形を変えずに済むように、日ごと・人ごとの集計の「印ごとの数」を、`daily_stats` の列から、新しい表 `daily_labels`（日・人・印・数の1行ずつ）に移す（ADR 0016）。
**受け入れのテスト `work/tests/test_daily_stats.py`・`work/tests/test_db.py`・`work/tests/test_purge_user.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `db.py`・`daily_stats.py`・`purge.py` の3つだけ。標準ライブラリだけを使う。

### 1. `work/neplector/db.py`

(a) `SHARED_SCHEMA` の `daily_stats` から、印の7つの列（`question` `answer` `proposal` `livening` `insight` `celebration` `gratitude`）を消して、次の形にする：

```sql
CREATE TABLE IF NOT EXISTS daily_stats (
    day TEXT NOT NULL,
    user_id TEXT NOT NULL,
    messages INTEGER NOT NULL DEFAULT 0,
    replies_sent INTEGER NOT NULL DEFAULT 0,
    replies_received INTEGER NOT NULL DEFAULT 0,
    reactions_given INTEGER NOT NULL DEFAULT 0,
    reactions_received INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, user_id)
);

CREATE TABLE IF NOT EXISTS daily_labels (
    day TEXT NOT NULL,
    user_id TEXT NOT NULL,
    label TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (day, user_id, label)
);
```

(b) `open_shared` を、次のとおりにする（古いファイルの `daily_stats` に `question` の列があれば、表を消してから作り直す。集計は台帳から作り直せるので消してよい）：

```python
def open_shared(path: str | Path) -> sqlite3.Connection:
    """開いて、meta に schema_version が無ければ書く。印ごとの列を持つ古い daily_stats は作り直す（タスク 0014）。"""
    file = Path(path)
    if file.exists():
        old = sqlite3.connect(file)
        try:
            columns = [row[1] for row in old.execute("PRAGMA table_info(daily_stats)")]
            if "question" in columns:
                with old:
                    old.execute("DROP TABLE daily_stats")
        finally:
            old.close()
    conn = _open(path, SHARED_SCHEMA)
    with conn:
        conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    return conn
```

`SCHEMA_VERSION` は 1 のまま（まだサービスが読んでいないため。Claude が docs に書く）。

### 2. `work/neplector/daily_stats.py`

- `from .reading import LABELS` を消す（印の名前は、`current_labels` にあるものを何でも数える）
- `rebuild_daily_stats(shared, tz, days=None)` の引数と、`daily_stats` の5つの数の数え方は、今のまま
- `daily_stats` の行：5つの数がすべて 0 なら書かない（今と同じ考え方）
- 印：`current_labels` と `messages` をつないで、（その発言の日、投稿者、印）ごとに数え、`daily_labels` に `(day, user_id, label, count)` で書く。数が 0 の行は書かない
- `days` の扱いは `daily_stats` と同じ：None なら `daily_labels` を全部消して作り直す。日の一覧があれば、その日の行だけ消して作り直す。`days` が空の一覧なら何もしない
- 先頭の説明文は今のままでよい

### 3. `work/neplector/purge.py`

`purge_user` の `shared.execute("DELETE FROM daily_stats WHERE user_id = ?", (user_id,))` の次の行に、
`shared.execute("DELETE FROM daily_labels WHERE user_id = ?", (user_id,))` を足す。ほかは変えない。

### 気をつけること

- テストの ID・日時・印の名前を作り替えない。テストを読んで、期待している値をそのまま確かめる
- SQL の文字列を複数行で書くときは、`"""` を使う
