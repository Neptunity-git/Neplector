# 0062: NECO への同期のための例外2つ（bot が times を見ること・本文の写しを持つこと）と、追記の告知

- 日付: 2026-11-21
- 状態: 採用中
- 元の下書き：TimesSyncSystem の `docs/handoff-neplector.md` の 1・2・3（TimesSyncSystem の ADR-0005 判断3・ADR-0006・ADR-0008・ADR-0010）
- 関連: [0026](0026-services-off-machine-own-bots-api-only.md) 判断1・判断3（例外を足す）、[0028](0028-bodies-through-api-and-api-keys.md) 判断1（例外を足す）、
  [0035](0035-one-community-across-servers-and-sync.md) 判断3・判断6、[0040](0040-read-whole-categories-and-forward-contents.md)（同期サービスの bot の権限は同期を作るときに決める）、
  [0042](0042-one-notice-only.md) 判断2（告知に無いことを始めるときは改めて知らせる）、[0061](0061-service-webhook-author-from-name-suffix.md)

## きっかけ

NECO（Neptunity のメンバー限定の SNS。TimesSyncSystem）は、Neplector の API から times の発言を受け取って NECO の投稿として写し、
NECO で書いた投稿とリアクションを times に書き戻す。これには Neplector の決まりの2か所とぶつかるところがある。

- 0026 判断1：サービスの bot には、会話のチャンネルを「見る」権限を付けない。ところが bot がリアクションを付けるには、そのチャンネルの `READ_MESSAGE_HISTORY` が要る（Webhook にはリアクションの機能が無い。0040 で「同期を作るときに決める」としていた）
- 0026 判断3・0028 判断1：サービスは本文を貯めない。ところが NECO は、写した投稿の本文を自分のデータベースに持つ（それが NECO の画面に出る投稿そのもの）

発案者は、どちらも下書きの案のとおり認めた（2026-11-21「１，２：OK」）。

## 判断1: NECO の bot に、times のフォーラムを見る権限を付けてよい（0026 判断1 の例外）

**決めたこと**：NECO の bot に、**times のフォーラムだけ**（拠点A の times_for_all と、これから作る 拠点B の times。TimesSyncSystem の ADR-0010）
「チャンネルを見る・リアクションを付ける・メッセージの履歴を読む」を付けてよい。

- 0026 判断1 の理由は「見えると、外れた人の発言まで Neplector を通らずに届く」こと。NECO の bot は Discord の知らせ（ゲートウェイ：Discord から知らせが届き続ける仕組み）につながらず、
  REST の窓口（1回ずつ頼む窓口）で、リアクションを付ける・外す、絵文字の一覧、ユーザー名、メンバーのロールを引くだけ。発言を読む処理を持たないので、外れた人の発言は届かない（作りで守る。TimesSyncSystem の `src/lib/sync/outbound.ts`・`src/lib/discord.ts`）
- 特権の `MESSAGE_CONTENT`（本文を受け取る権限）は有効にしない
- **例外はこの1つだけ**。ほかのサービスで同じことが要るときは、そのつど ADR を足す
- 告知に「NECO の bot は times を見られるが、発言を読み取ることはしない」と書く（判断3）

**検討した選択肢**：

- 案A（採用）：times のフォーラムに限った例外
- 案B（却下）：Discord → NECO の向きだけにする。NECO で付けたリアクションが Discord に届かないので、発案者が却下

**引き換え**：「見る権限を付けない」は仕組みで守れていたが、NECO については「読む処理を持たない」という作りの約束になる。NECO の作りを変えるときは、この判断を見直す。
（追記 2026-12-06：NECO の bot がスラッシュコマンドを Interactions Endpoint で受けるようになっても、発言は読まないので、この判断は変わらない。ADR 0064 判断3）

## 判断2: 同期の写しは「本文を貯めること」に当たらない扱いにする（0026 判断3・0028 判断1 の例外）

**決めたこと**：NECO が times の発言を NECO の投稿として写し、その本文を NECO のデータベースに持つことを認める。ただし次を守る。

- 写しは、NECO の画面に出す投稿そのもの（サーバーどうしの同期で、相手のサーバーに写した発言と同じ。0035 判断3）。分析や検索のために別に貯めない
- 外れた人・消された発言・消されたスレッドは、`/v1/forget` を見て写しからも消す（NECO の同期係が10分ごとに見る）
- 編集・削除は Discord の元に合わせる（NECO では写しを編集しない。TimesSyncSystem の ADR-0006 判断1）
- 1年の期限（0005）は Neplector の中の本文の話で、写しには当てない（0035 判断6 と同じ）
- 写しの置き場所は、NECO のデータベース（VM-2 の SQLite。TimesSyncSystem の ADR-0008）と、画像・動画の置き場所（2026-11-21 の NECO の会議：20MB までは Discord、それより大きい動画は NECO 専用の Google ドライブに一時的に。低画質の控えも作る。決まりの正は TimesSyncSystem 側）。Neplector の外になるので、告知に書く（判断3）

**検討した選択肢**：

- 案A（採用）：同期の写しに限った例外
- 案B（却下）：認めない。NECO に本文が出せず、同期にならない

## 判断3: 1回の告知（0042）に書いていないので、追記を1回だけ両方のサーバーに出す

**決めたこと**：NECO への写し・NECO の bot が見ること・写しが Neplector の外に置かれることは、2026-11-09 の告知に無い。0042 判断2 に従い、
追記を**1回だけ**、拠点A と 拠点B の両方のサーバーに同じ文で出す（文は [design/notice-draft.md](../design/notice-draft.md) の「追記：NECO」）。

- 両方のサーバーにする理由：NECO は両方の拠点の times を1つのタイムラインに混ぜる（TimesSyncSystem の ADR-0010）。どちらの拠点の人の発言も写る
- 出す時期：できるだけ早く。遅くとも NECO の本番の切り替え（TimesSyncSystem の ADR-0009。2026-12-18 まで）の前。VM-2 の試しの同期は、すでに times を写している

## 用語メモ

- REST の窓口：「この発言にこの絵文字を付けて」のように、1回ずつ頼む Discord の窓口
- ゲートウェイ：Discord から新しい発言などの知らせが届き続ける仕組み。NECO の bot はつながない
