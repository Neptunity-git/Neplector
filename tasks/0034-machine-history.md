---
id: "0034"
title: 機械の様子の記録（machine_history.py）。書く・古い行を消す・読む
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0056-admin-screen-tabs-and-charts.md
- work/neplector/machine_status.py
- work/neplector/admin_usage.py
protected_files:
- work/tests/test_machine_history.py
human_review: false
expected_outputs:
- work/neplector/machine_history.py
test_command: bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest tests.test_machine_history"
qwen_self_report: n/a
auto_check: n/a
claude_review: n/a
retry_count: 0
resolved_directly: GPU の空きが 9.6GB で Qwen（12GB 要る）が動けなかったので、発案者の指示で Claude が main に直接書いた（コミット 2ee16f4。受け入れのテストは Windows・Linux で通る）
---
## Instructions

管理画面の「機械」のタブに、負荷・メモリ・ディスク・温度・バッテリーの推移の線グラフを出す（ADR 0056 判断3）。そのために、
機械の様子を5分ごとに1行ずつファイルに書き、7日より古い行は消し、グラフのために読み出す。
作るのは新しいファイル `work/neplector/machine_history.py` だけ。5分ごとに呼ぶ部分と画面は Claude が別に作るので、ここでは関数だけを書く。

**受け入れのテスト `work/tests/test_machine_history.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。テストは、Claude が使い捨ての実装で通ることを確かめてある（Windows と Linux の両方）。

### 決まり

- import してよいのは、標準ライブラリと、`from .admin_usage import read_jsonl`（ファイルを1行ずつ JSON として読み、辞書の行だけを返す。読めない行は飛ばす）と、
  `from .machine_status import Machine`（型のためだけ）
- ファイルの先頭：

```python
"""機械の様子の記録（ADR 0056 判断3）。5分ごとに1行書き、7日より古い行は消す。管理画面の推移のグラフのために読む。sudo は要らない。"""

from __future__ import annotations
```

- 「行の時刻」は、行の `"at"` を `datetime.fromisoformat` で読んだもの。時差の無い時刻は UTC とみなす（`replace(tzinfo=timezone.utc)`）。
  `"at"` が無い・文字列でない・読めない行は「時刻の無い行」

### 1. `HISTORY_KEEP = timedelta(days=7)`

### 2. `history_path(data: Path) -> Path`

`data / "admin" / "machine-history.jsonl"` を返す。

### 3. `snapshot(machine: Machine, now: datetime) -> dict`

`Machine`（`machine_status.py` を見る）から、1行ぶんの辞書を作る。キーと値：

- `"at"`：`now` を UTC に直し、秒より細かいところを捨てた ISO 形式の文字列（例 `"2026-11-17T03:00:30+00:00"`）
- `"load"`：`machine.load` の最初の数（1分の負荷）。`load` が None なら None
- `"cpus"`：`machine.cpus` そのまま
- `"memory_used"`：`memory_total - memory_available`。どちらかが None なら None
- `"memory_total"`：`machine.memory_total` そのまま
- `"disks"`：`machine.disks` の順に `{"path": ..., "free": ..., "total": ...}` のリスト
- `"temp_max"`：`machine.temperatures`（`(名前, 温度)` のリスト）の温度のいちばん大きいもの。空なら None
- `"battery"`：`machine.batteries` の最初の1つの `capacity`。空なら None
- `"on_mains"`：`machine.on_mains` そのまま

### 4. `record(path: Path, row: dict, now: datetime, keep: timedelta = HISTORY_KEEP) -> None`

`row` を1行としてファイルの終わりに足し、同時に古い行を消す。

- 今あるファイルを `read_jsonl` で読み、**行の時刻が `now - keep` 以上の行だけ**を残す（時刻の無い行・古い行は消す）。順番はそのまま。その後ろに `row` を足す
- 1行に1つ、`json.dumps(…, ensure_ascii=False)` で書く。行の終わりは `"\n"`
- **書きかけのファイルを残さない**：同じフォルダに一時ファイル（例 `machine-history.jsonl.tmp`）を書いてから `os.replace` で置き換える
- フォルダが無ければ作る（`path.parent.mkdir(parents=True, exist_ok=True)`）。ファイルが無ければ、`row` の1行だけのファイルになる

### 5. `read_history(path: Path, now: datetime, keep: timedelta = HISTORY_KEEP) -> list[dict]`

グラフのために読む。

- `read_jsonl` で読み、行の時刻が `now - keep` 以上かつ `now` 以下の行だけを、**時刻の古い順**に返す（時刻が同じならファイルの順）。辞書は読んだまま返す
- 時差の無い時刻と時差のある時刻が混ざっていても落ちない（上の決まりで UTC とみなしてから比べる）
- ファイルが無ければ `[]`

## Acceptance Criteria

- `test_command` が通る
- 作ったファイルは `work/neplector/machine_history.py` だけ
