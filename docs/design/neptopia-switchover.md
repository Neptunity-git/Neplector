# Neptopia を Neplector の上で動かすために（Neptalyst 側の作業への引き継ぎ）

Neplector 側の発案者・Claude から、Neptalyst（Neptopia）側の作業をする会話への申し送り（2026-11-03。同じ日に ADR 0026 で大きく書き直した）。
Neplector のコードや AI への指示には町の言葉を入れない約束（Neplector ADR 0001）なので、町に合わせる作業は Neptalyst 側で行う。

## 先に読むもの（Neplector の文書）

- [decisions/0026-services-off-machine-own-bots-api-only.md](../decisions/0026-services-off-machine-own-bots-api-only.md)：**いちばん新しい形**。下の「変えること」はこれに従う
- [design/data-model.md](data-model.md)：`shared.db` の表と列（API が返すものの元）
- [decisions/0025-data-api-for-developers.md](../decisions/0025-data-api-for-developers.md)：API の認可
- [design/services.md](services.md)：サービスを作る人向けの約束。**ADR 0026 より前の形**（`shared.db` を直接読む・Neplector がサービスを動かす）で書いてあり、API ができたら書き直す。覚え方（3）と、起きたときにしか取れない事実の数え方（4）は今も使える

## ADR 0026 で変わったこと（要点）

- Neptopia は、**ほかの開発者と同じく、Neplector の API からデータを取る**。`shared.db` を直接読まない（スタートラインをそろえるため）
- Neptopia は **自分の bot** を持つ。今の bot（Neptalyst の名前のもの）は、名前を Neplector に変えて Neplector のものになる
- Neptopia は **Neplector の機械の外**で、**自分の時刻に**動く。Neplector はサービスを動かさない
- Neptopia は **API から取った元のデータを貯めない**。毎回取り、自分で作ったもの（町の状態・表彰の記録など）だけを残す
- 外れた人・消された発言は、**API の「忘れるものの一覧」を取りに来て**消す（標準入力で渡す忘れるコマンドはやめる）

## Neptopia が変えること

1. **新しい bot を作る**（今すぐできる）：Discord の開発者ページで Neptopia のアプリを作る。**会話を読む権限（Message Content）は付けない**。
   サーバーでは、会話のチャンネルを「見る」権限を付けず、投稿するチャンネルだけに付ける（ADR 0026 判断1）。
   `/neptalyst me`・`stats` と投稿をこの bot に移す（コマンドの名前は Neptalyst 側で決める。`/neptopia me` など）。
   自分のアプリのコマンドなので、一覧のまるごとの置き換えでも `/neplector` は消えない（以前の「1つずつ登録に直す」は要らなくなった）
2. **データの読み方を1か所にまとめる**：API は、Neplector と同じ機械の中（`http://127.0.0.1:8787`）からつながる形でできた（2026-11-05・Neplector ADR 0031）。表ごとの汎用の窓口で、使い方は [design/api.md](api.md)。キーは Neplector の発案者が作って渡す（Neptopia 専用のキーを、発案者の個人のキーと分けて作る）。どのキーも、すべての表・印の理由の文・忘れるものの一覧を読める（Neplector ADR 0033）。町と表彰の計算が、データをどこから取るかを知らなくて済むように、取る部分を1つのモジュールにまとめておく。
   使うものは今までと同じ：印（`current_labels`）とその理由・会話のまとまりと空気（`current_segments`）・話題（`current_topics`）・日ごとの数（`daily_stats`・`daily_labels`）・名簿（`members`）・スレッドの題名・`meta` の `read_through`
   - 印は「最後に読んだ読み取り」だけを使う。覚えるときは `message_id`・`user_id` で（`reading_id`・`segment_id` は読み直すと変わる）
   - 3月14日からの全期間が、Neplector のやり方（版2の印）で読んである。Neptalyst の判定（`judgments.jsonl`）とは中身が違うので、町と表彰の点数の付け方は合わせ直しが要る
3. **Neptopia が読む表と、読み方の一覧を出す**：どの表を・どの期間・どのくらいの頻度で読むか。Neplector 側は、これをもとに API の形を決める。（許可を分けないので、印の理由の文も使える。Neplector ADR 0033）
4. **元のデータを貯めない**：API から取ったものを、ファイルやデータベースに写して持ち続けない。町の状態や表彰の記録のような、Neptopia が作ったものは持ってよい
5. **忘れるもの**：Neptopia が持つデータ（表彰の記録など）に、外れた人・消された発言が入っていたら消す。API の「忘れるものの一覧」（`/v1/forget`）を、前回の続きから取りに来る（形は api.md の4。30日より古いものは消えるので、少なくとも30日に1回は取る）。
   それまでの切り替えのあいだの扱いは、API を作るときに Neplector 側で決める。切り替えのあとは `opted_out.json` を読まない
6. **秘密の値**：Neptopia の bot の token・API の鍵・Webhook の URL は、Neptopia 自身の設定に置く。Neplector の `.env` の値は使わない
7. **比べる**：同じ期間で、今の町・表彰と、Neplector のデータから作った町・表彰を比べ、発案者に見てもらう。問題なければ切り替え、Neptalyst の取り込みと AI の読み取りを止める
8. **動かす場所**：Neplector の機械（Dell Wyse 5070）では動かさない。Neptopia をどこで動かすかは、まだ決めていない。
   Linux で動かすなら、Windows だけのものを入れない（町の画像の Chrome は Chromium に）

## 足りないものがあったら

API（もとは `shared.db`）に無くて町に要るもの（人の活動の統計など。Neplector の requirements 未解決事項6）は、Neptopia の中で計算するか、Neplector に「どのサービスにも使える形」で足すかを、発案者と決める。
Neplector に足すときは、Neplector の会話に戻して頼む（Neptalyst 側から Neplector のコードを直さない）。
