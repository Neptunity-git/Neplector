---
id: '0027'
title: サービスの設定に「忘れるコマンド」（forget）を足す（config.py）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- work/neplector/config.py
protected_files:
- work/tests/test_config_forget.py
human_review: false
expected_outputs:
- work/neplector/config.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
branch: task/0027-a1
attempt: 1
qwen_self_report: success
implementer_report: Service に forget 欄を追加し、_check_services で検証と構築を対応させた。受け入れテストは変更していない。
last_changed_files:
- work/neplector/config.py
auto_check: pass
review_reason: 'work/neplector/config.py で、Service の末尾に forget: tuple[str, ...] =
  () を追加し（指定のコメント付き）、_check_services で forget を知ってよいキーに加え、一覧メッセージも更新しています。forget が無ければ
  () になり、あれば「空でない文字列の配列」を検査して、違えば指定の ConfigError を出します。構築も Service(..., timeout, forget)
  の5つ目で渡しています。test_config_forget.py の4テストはいずれも、この実装で成り立つと読みました（forget=[] / 文字列 / 数の混じり
  → ConfigError で ''services.forget'' を含む。未知キー forget_command のメッセージに forget の一覧が入る。forget
  省略時は () で、テストが使う Service("b", ("echo",), (1,)) も通る）。テストは変更されておらず、差分もほぼ config.py
  のみで、指示の範囲外の変更は見当たりません。既存のキーの検査やメッセージは変わっていません。細かい点として、forget 行のコメントの前の空白が他の行より1つ多いだけで、動作には影響しません。なお、私はテストを実行していません（実装担当の報告の
  384 件 OK をもとにしています）。'
claude_review: pass
---
## Instructions

人が外れたり、発言・スレッドが消されたりしたときに、サービスにも「忘れて」と伝える（ADR 0019 判断4）。そのためのコマンドを、
サービスごとの設定（`neplector.toml` の `[[services]]`）に、任意で書けるようにする。伝える仕組みそのものは次のタスク（0028）で作る。
**受け入れのテスト `work/tests/test_config_forget.py` は Claude が書いてある。このテストは変えない**
（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。直すのは `config.py` だけ。

### すること

1. `Service` の最後（`timeout_minutes` の後）に欄 `forget: tuple[str, ...] = ()` を足す。行の終わりに
   `# 忘れるコマンド（ADR 0019 判断4）。データを自分で持たないサービスは空` とコメントを付ける
2. `_check_services` で：
   - 知ってよいキーに `forget` を足す。知らないキーのときのメッセージの一覧も `（name・command・hours・timeout_minutes・forget のどれか）` にする
   - `forget` が無ければ `()`
   - `forget` があるのに「空でない配列で、中身が全部文字列」でなければ、
     `ConfigError("neplector.toml の services.forget は、空でない文字列の配列で書いてください")`
   - `Service(name, tuple(command), tuple(sorted(hours)), timeout, tuple(forget))` のように、5つ目に渡す

### 気をつけること

- 今までの `Service("a", ("echo",), (1,))`（`forget` を渡さない作り方）も、そのまま使えること（テストの `test_forget_is_optional`）
- ほかのキーの確かめ方・メッセージは変えない（既存の `test_config.py` も通ること）
- 受け入れのテストは、Claude が使い捨ての実装で通ることを確かめてある
