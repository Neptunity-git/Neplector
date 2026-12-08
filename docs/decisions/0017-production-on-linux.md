# 0017: 本番は Linux を前提にする。開発は Windows

- 日付: 2026-10-31
- 状態: 採用中（方針を変えたら、このファイルは書き換えず、新しい ADR を作ってここを「廃止（NNNN で置き換え）」にする）
- 関連: [0009](0009-two-databases-one-process.md)（1つの常駐プロセス）、[0013](0013-services-are-optional-and-independent.md)（サービスの時間切れ）、
  [requirements.md](../requirements.md) の非機能要件「動く環境」

## 決めたこと

発案者：今は Windows で開発しているが、将来の本番の環境は Linux を想定する。

- **本番（常駐の `neplector serve`）は Linux で動かす前提で作る**。起こし直しは systemd（Linux の常駐の仕組み）に任せる
- 開発と試しの実行は Windows でもできるようにしておく（今の発案者の機械）。ほかのコミュニティが Windows で動かすことは止めない
- テストは Linux で必ず通す（teamNeo のオーケストレーターは WSL（Windows の中の Linux）でテストを動かしているので、今も通っている）

## 気をつけること

- ファイルの場所は `pathlib` で組み立てる。Windows だけのもの（`.cmd`・タスクスケジューラ・`chcp`）は、つなぎか開発用に限り、本体のコードに入れない
  （今あるもの：`scripts/members.cmd` とタスク「Neplector\members」。`neplector serve` ができたら消す約束）
- ファイルを読み書きするときは、文字コード（UTF-8）を必ず指定する（Windows の既定の文字コードに頼らない）
- サービスのコマンドを時間切れで止めるとき（0013 判断3）、Linux では子のプロセスもまとめて止められる（プロセスグループ）。`serve` を作るときに、そうする
- 時刻のずれ（タイムゾーン）は固定のずれで扱っている（Windows に tzdata が無いため）。Linux に移っても、そのままでよい
- 本番に移すときは、`data/`（2つの SQLite のファイルと設定）と `.env` を Linux の機械にコピーし、同じ bot で動かす

## 後で見直す条件

- 本番の機械と Linux の種類（ディストリビューション）が決まったとき（手順書に書く）
