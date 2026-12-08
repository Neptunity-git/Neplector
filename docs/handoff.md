# 引き継ぎ書：Neplector

> 2026-10-28、Neptalyst のプロジェクトで、発案者と Claude が相談して作った。このプロジェクトを始める Claude は、最初にこれを読む。

## 1. ひとことで

Neptalyst（Discord の会話から「町」と表彰を作るサービス）の中にあった「会話を集めて AI で読み取る部分」を、
**どんなサービスにも使える基盤**として作り直すプロジェクト。町のほうは **Neptopia** と改名して、Neplector の利用者の1つになる。

## 2. 読む順番

1. [proposal.md](proposal.md) — 何を作るか
2. [decisions/](decisions/) の 0001〜0016 — 決まったこと（発案者と合意済み）。ただし、古いものほど町（Neptalyst）の都合が残っていることがある。Neplector の仕様はサービスに振り回されない。使命（0015）に照らして、おかしければ発案者に相談する
3. [requirements.md](requirements.md) — 要件と、**未解決事項**（発案者に聞くこと）
4. [design/overview.md](design/overview.md)・[design/data-model.md](design/data-model.md) — 設計（「（案）」の部分は未了承。表の形は ADR 0012 で了承済み）
5. Neptalyst の側：Neptalyst のリポジトリの `docs/decisions/0048-split-collect-and-town.md`（分ける判断）と
   `docs/design/split-collect-and-town.md`（Neptalyst のコードを調べたメモ）

## 3. 決まったこと・決まっていないこと

**決まったこと**（ADR あり）：

- Neplector はサービスを知らない。汎用の情報と窓口を整える（0001）
- データは中央に集めず、各コミュニティが自分の機械で動かす（0001）
- 会話を読む bot は Neplector の名前（0001）。bot はコミュニティごとに1つで、サービスは bot を持たない（Webhook・コマンドの受け渡し・ログイン用の鍵で足りる）。導入の手間はできる限り減らす（0008）
- AI が書いた読み取りの理由（一文）は、サービスに渡してよい（0007）
- 除外は「Neplector から外れる = すべてのサービスから外れる」1種類（0001・0004）
- 学習に使われない有料 API。読み取りは Claude Haiku 5.5、名前の整理は Sonnet 5.5。モデルと指示の版を残す（0002）
- AI に渡す範囲・前処理・根拠の確かめ方は Neptalyst のやり方を引き継ぐ（0003）
- 外れた人・削除されたアカウント・消された発言は、本文ごと消す（0004）
- 本文は1年で消す（0005）
- 話題の名前の付け方とまとめ方（0006）
- Neplector は必須、サービスはコミュニティごとに選べるオプションで、互いに依存しない。サービスの失敗・時間切れは記録して次へ進む（0013）
- 台帳に、リンク・添付の種類・メンション・ロール・ボイスチャンネルの出入り・Discord のイベントを足す。後から取れないもの（メンバー・ロール・ボイス・イベント）から作る（0014）
- 使命は「どんなサービスでも作れる確かな材料」。読むのは会話が落ち着いたとき（2時間空いたら）。Neplector は「何が起きたか」を読み、評価はサービスが決める（0015）
- 本番は Linux を前提にする。開発は Windows。Windows だけのもの（`.cmd`・タスクスケジューラ）は、つなぎか開発用に限る（0017）
- 発言の印は汎用の20種類。理由の文に心や体の状態・悩みを書かない。リアクションに意味（25種類）を付ける。空気と出来事は読まない（0016）
- 持つデータは、町の都合ではなく「ありそうなサービス」から決め直している途中（[design/use-cases.md](design/use-cases.md)。読み取りの形と同意は未決）

**Claude の提案で、了承前のもの**（設計書の「（案）」）：

- （了承済み → ADR 0009）SQLite を2つのファイルに分ける
- （了承済み → ADR 0009）1つの常駐プロセスで動かす
- （了承済み → ADR 0010）AI の読み取りを「発言ごとの印」にする
- （了承済み → ADR 0012）設定ファイルは TOML
- （了承済み → ADR 0012）表の形（[design/data-model.md](design/data-model.md)）。スレッドの題名はサービスに渡すことにした
- （了承済み → ADR 0011）外れた人の発言は台帳から完全に消す。コマンドは `/neplector optout`・`optin`
- コードの置き場所（[design/overview.md](design/overview.md) の6）と、サービス向けの読み取り用の関数（`neplector.share`）

**未解決事項**：[requirements.md](requirements.md) の最後の節。

## 4. 次にやること

**今の状況（2026-11-09）**：下の番号は経緯で、書かれた当時のもの。今と違う所は、次のとおり。

- 町（Neptalyst）は休業して止まった。bot の名前は Neplector になった。告知はまだ。外れた人は今0人で、Neptalyst の除外のファイルも空（切り替えのときに設定の `excluded_ids_file` を消すだけでよい）
- 作ったもの：発言の即時記録と変更の記録（ADR 0036）、times の速報と応答先（ADR 0030。会話を待つ時間の1時間化はまだ）、1導入で複数サーバー（ADR 0035。2つ目のサーバーはまだ足していない）、`/v1/changes`・`/v1/texts`・`attachment_files`、本文の `shared.db` への移動（ADR 0028。設定 `api.bodies_from` を書くまで閉じている）
- 同期はサービスの仕事で、Neplector には入れない（発案者。ADR 0035 判断3）。Neplector は、要望で育つデータ整備の基盤（ADR 0036 判断1）
- 2026-11-09：サービスから見た穴を点検して直した（ADR 0039・[design/service-gaps.md](design/service-gaps.md)。要望が来たら足すものの一覧もここ）。本番機の設定一式と切り替えの手順は [design/cutover.md](design/cutover.md)。Linux で全テストと API の systemd の設定を確かめた
- 2026-11-09：カテゴリごとに読む・転送の中身（ADR 0040）。読むカテゴリは運営者が選んだもの（2つのサーバーで同期しているカテゴリを含む。同期の対象なので、発案者：必ず読む）、参加の受付などのチャンネルは除外。過去分を埋め、動いている API を実データで確かめた
- 告知は本番のサーバーに 2026-11-09 に出した。**Neplector の告知は1回だけ**（発案者。ADR 0042）。第二拠点にも出た（発案者が確かめた）。第二拠点は設定に足した（読むチャンネルは ADR 0040 の本番の設定）（[design/notice-draft.md](design/notice-draft.md)）
- 2026-11-10：Discord とのやりとりを discord.py（2.7.1）の公開の使い方に移した（**移行は完了**。ADR 0046・[design/discord-py-mapping.md](design/discord-py-mapping.md)）。
  内訳：棚卸し・変換係（`discord_shapes.py`）・ゲートウェイ（`bot.py`。本番の serve を 04:49 に入れ替えた）・コマンドの返事と登録（`discord_replies.py`・`CommandTree`）・頼みごと（`discord_client.py`。serve の外のコマンドは、そのあいだだけつなぐ `bot.connected`）・`websockets` を外した。Neplector の API の仕様は変えていない（変わったのは「興味あり」の数が最大30分遅れることだけ）。
  あわせて `/neplector key` の画面を Discord の新しい画面部品（Components V2。色の付いた枠・キーごとの「管理」ボタン）にした（働きは同じ。発案者が見て確かめた）
- 2026-11-11：コマンドとキーの画面を discord.py の流儀に書き直した（ADR 0047。`app_commands.Group`・ボタンは `DynamicItem`・入力欄は `Modal`）。`discord_replies.py` は無くした。discord.py の受け口は `bot_client.py`。serve は 15:30 に再起動し、`neplector restore`（添付は discord.py の `Attachment.read()` で取る）も確かめた。**`/neplector key`・`optout` の操作の確認はまだ**
  あわせて、頼みごとの窓口を `discord_requests.py`（`DiscordRequests`）に改名し、intents を discord.py の名前で書くようにした。Discord との境目の今の形は [design/serve.md](design/serve.md) の2
- 2026-11-11 15:36：確認のつもりで発案者が `/neplector optout` → `optin` をした（Claude が勧めた。**本番で記録を消す操作を確認に使わない**）。発案者の記録が消え、ロールの記録（role_snapshots）も消えたので、発案者のキーで動く同期サービスが 403 で止まった。`neplector members` でロールを記録し直して 15:51 に戻った。発言などは `backfill --since 2026-03-01 --no-reread` で取り直し（16:42 に終わった。発言 3,792 件が戻った）、ボイスの出入り・リアクションの時刻・ロールと在籍の記録は 11/10 19:00 UTC のバックアップから発案者の行だけ戻した。その後、発案者が「費用は最小で直す」と決め、Claude が一度きりのスクリプトで直した（コードには入れていない）：AI の読み取りは、発案者の発言を含む会話だけを、発案者の発言にだけ印を付ける形（`readable`）で読み直した（1,561 会話・3,628 件・$1.37。ほかの人の読み取りは書き換えていない）。応答先は、返信ボタンの 228 件を `reply_to_id` から入れ直し、AI の 18 件は外して次の処理で読み直させた。**戻していないもの**：ほかの人の印の「相手」（感謝・お願いの相手、賛成・答えの相手の発言）のうち、発案者を指していたもの。理由の文から戻せるかを試したが、理由に1人だけ出てくる人が相手だった例は既存の 73 件中 0 件で、使えなかった。ほかの人の発言を読み直さないと戻らない。外れた人のキーは、戻っても次の名簿の記録（最大30分）までは 403 のまま
- 2026-11-14：同じ会話の組（ADR 0035 判断7・0048。`pairs.py`・表 `conversation_pairs`・設定 `linked_categories`）。2つのサーバーの同じ名前のチャンネルを1つの会話として読む。11/9 からの分は組として読み直す
- 2026-11-16：**本番を IdeaPad（Debian 13）に切り替え、API を公開した**（[design/cutover.md](design/cutover.md) の「実施の記録」と「本番の操作」。ADR 0051）。発案者のサービスは、同じ機械の1つの VM の中のコンテナで動かす（ADR 0052。作るのはこれから）
- 2026-11-17：2か所目の写し（HDD）のコードを書いた（ADR 0053。毎時と、外れた人の一覧が変わったとき。設定 `backup_dir`・`neplector restore --from`）。**本番の機械での作業（HDD を消してつなぐ・設定を足す・確かめる）はまだ**（cutover.md の6）
- 2026-11-18：**本番を Proxmox VE の上の VM-1（`neplector`）に移した**（ADR 0057。手順と実施の記録は NeoInfra の文書）。HDD の写し（cutover.md の6）も VM-1 で入れた
- 残り：VM-2・VM-3（ADR 0057）・今の PC の片付け（無効にしたタスク・つなぎの `scripts/`・1週間後に `data` と `.env`）。（済み：告知・機械の移動・API の公開。`/neplector key` の画面と開発者向けの説明は ADR 0043・0044）。見張りは止めずに知らせるだけにした（ADR 0041）。読み取りでは、リアクションの意味（0016）、人と物事のまとめ（締め切り 2027年3月14日）、知見の実験（0034）

1. （済み：2026-10-29、ADR 0011・0012）発案者と、設計の「（案）」と未解決事項を決める。決めたら ADR（0011〜）にする
2. （済み：2026-10-29）**最初の実装作業は、Neptalyst からコードを持ってくること**（下の6の手順）。表で「そのまま」「ほぼそのまま」「使う」としたファイルと、
   そのテストを、Neplector の `work/` にコピーしてコミットする。ここまでは Claude が行う（Qwen は Neptalyst のフォルダを見られないため）
3. （途中：2026-10-29）実装のタスクに分ける。Qwen に任せやすいもの（仕様とテストが決まった純粋なロジック）から順に。
   通信（Discord・AI）と `.env` の扱いは、Claude が直接書く（teamNeo の「Qwen に任せるか、Claude が直接書くか」）
   - できたもの：SQLite の2つのファイル（`db.py`）、台帳への書き込み・削除・除外（`ledger.py`・`purge.py`・`private_state.py`）、
     AI の読み取り（`labeling_prompt.py`・`labeling.py`・`window_reader.py`・`thread_loader.py`・`reading_store.py`）、
     話題の整理（`topic_step.py`）、日ごとの集計（`daily_stats.py`）、設定（`config.py`）、1回の処理（`cycle.py`）、
     取り込み（`fetch.py`）、`python -m neplector cycle`（`cli.py`）。コードは `work/neplector/` に平らに置いている（overview の6の案のフォルダ分けはしていない）
   - メンバーとロールの記録（`members.py`・`python -m neplector members`）：できた。Discord のイベント（`events.py`）も同じコマンドで取る（2026-10-31）。つなぎとして、Windows のタスクスケジューラの「Neplector\members」（`scripts/members.cmd`）が毎日4時・16時に動かしている（ログインしているあいだだけ）。**常駐の bot（`neplector serve`）ができたら、このタスクと `scripts/members.cmd` を消す**（発案者と約束）
   - 読み取りの作り直し（ADR 0015・0016）：できた。日ごとの印の数を `daily_labels` に（0014）、版2の印（0015）、会話の切り出し（0016）、会話ごとの読み取りと `read_cursors`（0017）、1回の処理の切り替えと `meta.read_through`・設定の `settle_hours`・`max_span_hours`・`max_messages`（0018）。12時間の区切りの読み取り（`window_reader.py`）は消した。2026-11-12 に、使われなくなった Neptalyst の名残（`judge.py`・`store.py`・`snapshot.py`・`tick.py` と、JSON のファイルに保存していた頃の関数）もテストごと消した
   - 常駐の `neplector serve`（[design/serve.md](design/serve.md)・ADR 0018）：できた（2026-10-31）。ボイスの出入り（`voice.py`・0019）、時刻の判定と設定（`schedule.py`・0020）、知らせの振り分け（`gateway_events.py`・0021）、仕事のスレッド・鍵（`serve.py`）。毎時0分と30分に1回の処理とメンバー・ロール・イベントの記録（2026-11-05 に毎時40分から変えた。ADR 0029）、4時0分に7日分の取り込み直し。Neptalyst と同じ bot なので、切り替えまでスラッシュコマンドは置かず、Neptalyst の除外の一覧（設定の `excluded_ids_file`）も読む。Python はプロジェクトの `.venv`。Windows では `scripts/install-serve.ps1` でタスク「Neplector\serve」を登録し、つなぎの「Neplector\members」と `scripts/members.cmd` を消す。Linux は `deploy/neplector.service`
   - 過去の取り込みの前の見直し（2026-11-02、[design/before-backfill.md](design/before-backfill.md)・ADR 0019〜0022）：できた。リアクションの時刻・発言の事実（リンク・添付・メンション・ピン留め・投票・種類・編集）・画像だけの投稿も数える・ロールと在籍の期間のビュー・bot が知らせを受けていた期間・毎日の暗号化したバックアップ（Discord の管理者だけのチャンネル）・スレッドの題名の変更・忘れるコマンド。サービスを作る人向けの説明は [design/services.md](design/services.md)
   - 過去の取り込み（`neplector backfill --since 2026-03-01`）：できた（2026-11-02 23:10）。2026-03-14 からの発言 17,319件・52スレッドを取り直し、本文のある 16,587件を全部読んだ（読めなかった会話 0・費用 約 $3.51）。はじめは前からの `read_cursors`（どこまで読んだか）のせいで古い発言が「読んだ」扱いになり、2,955件しか読まれなかった。`backfill` が `read_cursors` を巻き戻すように直して読み直した（それより前に読んだ約3,000件は2回読まれたが、サービスは `current_labels` で最後の読み取りだけを見る）
   - 残り：費用の見積もりだけの実行、`neplector setup`、Webhook とコマンドの受け渡し
   - タスク 0010 から、受け入れのテストを Claude が先に書いて `protected_files` に入れている（teamNeo ADR-0015。一発合格率を teamNeo に報告する）
4. **切り替えまでの順番**（2026-11-02 に発案者と決めた。overview の7の「Neptalyst の読み取りを取り込む」はやめ、全期間を Neplector のやり方で読み直した）
   1. 過去の取り込みの確かめ：できた（2026-11-02）。Neptalyst の記録（`snapshot.json`）と発言の ID で比べ、両方にある 17,326件。Neptalyst にだけある1件は、Discord で消された発言（Discord に聞いて 404）。印は本文のある発言の約7割に付き、月ごとの割合に大きな偏りは無い（4〜7月は 0.66〜0.70個／発言、8〜10月は 0.77〜0.82個）。`daily_labels` の合計と `current_labels` の数が合う
   2. 切り替えの準備（Neplector 側）：サービスを1回の処理から切り離し、設定の `hours` の時刻に `serve` から動かす。`/neplector optout`・`optin`。コミュニティへの告知の下書き（ボイス・リアクションの時刻・投票を記録すること、外れ方、読む係の名前）。**告知は切り替えの前に出す**（発案者が投稿）
      - 2026-11-03：サービスの時刻と `/neplector optout`・`optin` はできた（ADR 0024。コマンドは設定の `slash_commands = true` で有効になる。タスク 0029 は Qwen が1回で合格）。`/neptalyst me`・`stats` は、当面 Neptalyst の bot が答える（発案者が決めた。0024 判断2）。告知の下書きは発案者に渡した
      - 切り替えの手順（0024 の結果）：Neptalyst のコマンドの登録を「1つずつ」に直す（Neptalyst 側）→ 告知 → `slash_commands = true`・サービス（Neptopia）を設定に足す → Neptalyst の外れた人を `excluded` の `source = 'command'` に直す → `excluded_ids_file` を消す → Neptalyst の取り込みと読み取りを止める
   3. Neptopia を `shared.db` で動くように直し、今の町・表彰と比べる。**この作業は Neptalyst のプロジェクトで、別の会話で行う**（Neplector に町の都合を入れない。ADR 0001）。問題なければ切り替え、Neptalyst の取り込みと読み取りを止める
   4. そのあと、人と物事のまとめ（締め切り：最初の本文が消える 2027年3月14日より前。ADR 0015 判断2）
   - **サービスの認証と認可**（ADR 0023）：秘密の値をサービスに渡さないのは、できた。Webhook は説明に書いた。サービスを別の OS のユーザーで動かすことは、本番（Linux）に移すときに作る。それまで、コミュニティの人のサービスは動かさない
5. **切り替えのあとの順番**（2026-11-03 に発案者と決めた）
   1. Neptopia 側の作業：Neplector の仕様の申し送りは [design/neptopia-switchover.md](design/neptopia-switchover.md)。発案者が Neptalyst のプロジェクトで別の会話を始めて渡す
   2. 告知の書き直し：下書きは [design/notice-draft.md](design/notice-draft.md)。ADR 0025 の「開発者が API で取り出せること・開発者の約束」を足し、2000文字に収める。「開発者が取り出すのは嫌」という人が断れるコマンドを置くか（0025 の未決定）を、そのとき発案者と決める。**告知は切り替えの前**
   - **2026-11-03 に形が大きく変わった（ADR 0026）**：サービスは自分の bot を持ち、Neplector の機械の外で動き、Neptopia も含めて API から毎回取る（元のデータは貯めない）。
     今の bot は名前を Neplector に変え、Neptopia は新しい bot を作る。下の3・4と、上の4の切り替えの手順（Neptopia を `shared.db` で動かす・設定の `hours` で動かす）は、0026 に合わせて組み直す。**やる順番は 0026 判断8**（機械の中だけの API → Neptopia を API で切り替え → 機械を買って移す → API の公開と開発者のログイン）。ネットワークは ADR 0027（家のルーターは触らず、機械が自分で守る）
   3. **Linux に移す**：**機械は Dell Wyse 5070（中古）を2台**（0026 判断6）。A 台は Neplector 専用、B 台は予備（コールドスタンバイ）・A 台の見張り・バックアップの受け取り。`deploy/neplector.service`・バックアップから戻す試し・API を本体と別の OS のユーザーで動かす（0025 判断4）・B 台が1時間ごとに写しを取りに行く（0026 判断7）
   - **2026-11-05：0026 判断8 の1（機械の中だけの API）ができた**（ADR 0031・[design/api.md](design/api.md)）。`neplector api`（127.0.0.1:8787）・表ごとの汎用の窓口・入れるのは `member` のロールを持つ人（ADR 0032。ホワイトリストはやめた。設定は `[api] role = "member"`）・入れたキーは、すべての表・理由の文・忘れるものを読める（ADR 0033。キーごと・人ごとの許可はやめた）・`neplector key new/list/label/delete`（画面ができるまでのつなぎ）・忘れるものを `data/api/forget.db` に30日・問い合わせの記録。Windows では `scripts/install-api.ps1` でタスク「Neplector\api」を登録した（2026-11-05）。**これはつなぎ。機械を Linux に移したら、このタスクと `scripts/api.cmd`・`scripts/install-api.ps1` を消す**（発案者と約束）。次は判断8 の2（Neptopia を API で切り替える。Neptalyst 側）
   4. **API**（ADR 0025・0026）：データは Neplector が持ち、開発者とすべてのサービス（Neptopia も）は読み取り専用の API から取る。名前は仮にしない。認可は `member` のロールだけ（0032 でホワイトリストをやめた）。入れたキーはすべてを読める（0033。読むチャンネルは member が見られるところだけ、を変えない）。**鍵は ADR 0028 で変えた**：期限なしのランダムな API キーを、本人が `/neplector key` の画面で作る・ラベルを付ける・消す（ログインと二段階認証の確認はやめた）。**本文も渡す**（0028・0033。告知を書き直してから開ける。告知の「誰が外れたかは分からない」も直す。本文の表は API を作るときに `shared.db` へ移す）。API は Cloudflare Tunnel で公開し、見張りの画面（自動で止める・どこからでもできるのは見ると止めるだけ）は Tailscale の中だけ。忘れるものの一覧も API で配る。ネットワークの設計は別の ADR で決める
   5. 開発者向けの説明とひな形（[design/services.md](design/services.md) を土台に）
   6. **応答先の3段の読み取り**（ADR 0030。2026-11-05 に発案者と決めた）：発言ごとに親を1つ（new・continuation・reply）。即時（発言が届いたら記録）・速報（設定で選んだチャンネル＝times だけ、1〜5分で応答先を読む）・確定（会話が1時間落ち着いたら印・話題、ほかのチャンネルの応答先）。AI への指示は `work/experiments/reply_structure/run.py` の `original` ＋機械の確かめ（親が2つ以上なら後のもの）。実験の結果は 0030 に。API との前後は未決定（即時の記録は今の Windows でも作れる）

## 5. Neptalyst のコードとの対応

元は Neptalyst のリポジトリの `work/neptalyst/`。テストは `work/tests/`（499件、約2秒。2026-10-28 時点）。

| 元のファイル | Neplector での扱い |
|---|---|
| `discord_client.py` | ほぼそのまま（REST。429 の待ち・ページめくり）。投稿の関数はログと DM にだけ使う |
| `bot.py` | ゲートウェイの部分を使う。コマンドは除外・復帰だけにし、発言の削除・編集の知らせを受けるようにする（intents を変える） |
| `collector.py` | 作り直す（チャンネルごとの続きから・削除の検出）。フォーラムのアクティブ・アーカイブ済みの取り方はそのまま使える |
| `models.py` | 使う（`Message`・`Thread`）。町の部門名（`CATEGORY_LABELS`）は持ってこない |
| `preprocess.py`・`transcript.py` | ほぼそのまま（仮名・除外の置き換え・会話の文章化・長いスレッドの分割） |
| `judge.py` | 作り直す。依頼文を「発言ごとの印」の形にし、対象（誰に・どの質問へ）も出させる。根拠の確かめ方はそのまま |
| `scene.py` | 空気・話題・出来事の部分を使う。作風タグ（`STYLE_TAGS`）と建物の型（`ARCHETYPES`）は持ってこない。依頼文の「町の様子に使います」も消す |
| `topics.py` | 名前の整理（`consolidate`・`canonical`・「日常の雑談」）を使う。見た目の部分（`assign_styles` など）は持ってこない |
| `pipeline.py` | `run_period`（区切りの読み取り）の考え方を使う。点数と表彰（`build_result`）は持ってこない（サービスの仕事） |
| `store.py`・`snapshot.py` | 作り直す（SQLite）。`snapshot.py` は Neptalyst のデータの取り込みにだけ使う |
| `optout.py` | 考え方を使う。消す範囲を広げる（本文も） |
| `llm.py` | 使う。Haiku 5.5 用に直す（effort・`max_tokens`・料金表） |
| `tick.py` | 区切りの計算と追いつき（`window_ends_between`）を使う |
| `activity_log.py`・`env.py` | そのまま |
| `community_stats.py` | 未決定（requirements の未解決事項6）。計算は汎用だが、今は町のグラフ用 |
| そのほか（`town.py`・`layout.py`・`growth.py`・`awards.py`・`notify.py`・`profiles.py`・`stats_*`・`town_server.py` など） | 持ってこない（Neptopia の仕事） |

## 6. 同じものを作り直さないための決まり

Neptalyst の収集の部分は、約1か月、毎日動かして直してきたもの（テスト 499件）。落とし穴の多くは、もうコードに入っている。

- **Neptalyst に同じ働きのコードがあるものは、まずそれを持ってくる**。一から書いてよいのは、上の表で「作り直す」としたもの
  （`collector.py`・`judge.py`・`store.py`）と、Neptalyst に無いもの（`private.db`/`shared.db`、削除への追従、`neplector setup`、コマンドの受け渡し）だけ。
  「作り直す」ものも、元のファイルを読んでから書く（ページめくり・429 の待ち・返事の確かめ方などは、そのまま使える）
- **持ってくる手順**（Claude が行う。Qwen はこのプロジェクトにコミットされたものしか見られないため）：
  1. 表のファイルと、対応するテスト（`work/tests/test_<名前>.py`）を、Neplector の `work/neplector/`・`work/tests/` にコピーする
  2. パッケージ名（`neptalyst` → `neplector`）と import を直し、テストを通す
  3. コピーしたものに、実データ（実際の発言・ID・名前）が入っていないことを確かめる（Neptalyst のテストは架空の会話で書かれている）
  4. 「Neptalyst の ○○ から持ってきた（コミット ○○ の時点）」とコミットのメッセージに書き、コミットする
  5. そのあと、Qwen に直させるタスクでは、そのファイルを `context_files` に入れる
- **細かい決まりは、Neptalyst の設計書と ADR に書いてある**。作る前に、関係するものを読む：
  `Neptalyst/docs/design/pipeline.md`（データ型・取り込み・前処理・判定の確かめ方の細かい決まり）、
  `Neptalyst/docs/decisions/`（ADR 0003・0004・0005・0016・0018・0022・0032・0039・0040・0047 が収集に関係する）
- **切り替えたあと、Neptalyst（Neptopia）側の収集のコードは消す**。同じコードを2か所で直し続けないため（Neptopia 側の切り替え計画に入れる）
- Neptopia と Neplector の両方で要るもの（Discord の REST の部品など）は、当面それぞれに持つ。共通の部品として切り出すのは、3つ目のサービスで同じものが要ったとき

## 7. 気をつけること

- **実データ**：Neptalyst の `data/` には、実際のコミュニティの会話が入っている。テスト・コミット・Qwen の作業場所・タスクの文に入れない
- **動いているサービス**：Neptalyst は毎日10時・22時に動いている（Windows のタスクスケジューラ）。切り替えまでは止めない。
  Neptalyst のデータを取り込むときは、コピーを使い、元のファイルを書き換えない
- **同意**：読む係の名前が変わるので、切り替えの前に告知し直す（Neptalyst の `docs/notices/consent.md` が今の文面）
- **Neptalyst で分かった落とし穴**：文脈の発言を根拠に残すと過去の数が変わる（0003 判断3）／名前の整理は黙って失敗しやすい（0006 判断2）／
  AI の返事は打ち切り・拒否があり得る（数えて記録する）
- **名前**：bot とコマンドの名前は Neplector。町の名前は Neptopia（Neptalyst のフォルダ名は、Linux への移行のときに変える）
