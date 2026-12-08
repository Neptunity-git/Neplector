# 要件定義：Neplector

> このファイルは常に最新版のみを保持する（過去の変更履歴は残さない）。
> 決定の経緯・理由は [decisions/](decisions/) のADRを参照。設計の詳細は [design/](design/)。

## 機能要件

### 取り込み

- 設定した時刻（既定は毎日10時と22時）に、Discord の API で、設定したチャンネルの会話を取り込む
- 対象：公開のテキストチャンネル、フォーラムチャンネルのスレッド（アクティブとアーカイブ済みの両方）。非公開のスレッド・チャンネルと DM は対象外
- 取り込むもの：発言（本文・日時・投稿者・返信先・添付の有無）、リアクション（絵文字と、付けた人）、スレッドの題名とタグ、投稿者の表示名とアイコン
- チャンネル・スレッドごとに「どこまで取り込んだか」を覚え、続きから取り込む
- Discord で消された発言は、Neplector からも消す。編集された発言は、本文を新しくする（[decisions/0004](decisions/0004-consent-and-optout.md) 判断5）
- 過去の会話は、1回きりの取り込み（バックフィル）で取る。除外のコマンドが動いてから行う
- メンバーの一覧と、サーバーに入った日を記録する（統計の分母になる）

### 読み取り（AI）

- 決めた時刻の区切りごとに、区切りの中に発言のあったスレッドを AI に渡す（範囲は [decisions/0003](decisions/0003-what-ai-reads.md)）
- 発言ごとの読み取り（印）：質問した・質問に答えた（どの質問へ）・提案した・盛り上げた・鋭い意見・祝った（誰を）・感謝した（誰に）
- 会話のまとまりごとの読み取り：空気（5つから1つ）・話題（最大3つ。名前は具体的な一語）・出来事（企画が始まった・お祝い・歓迎）
- 読み取りの根拠の発言を、機械的に確かめる。確かめられないものは使わない
- 読み取りごとに、モデル・指示の版・日時を残す（[decisions/0002](decisions/0002-ai-provider-and-model.md)）
- 似た話題の名前をまとめる（[decisions/0006](decisions/0006-topic-names.md)）
- 後から読み取りの種類を足したときは、本文が残っている期間（1年）の分を読み直せる

### 窓口（サービスへの受け渡し）

- サービスは、Neplector の「共有データベース」を読み取り専用で開いて読む（[design/overview.md](design/overview.md)）
- 共有データベースに入れるもの：発言の台帳（本文なし）、スレッドの題名（[decisions/0012](decisions/0012-shared-data-shape.md)）、メンバーの名簿、読み取りの結果、話題の名前の表、日ごとの集計、処理の記録
- 共有データベースに、除外した人のデータは入れない。会話の本文は、API を作るときに共有データベースに移し、告知のあとに API で渡す。API に入れるのは `member` のロールを持つ人で、入れたキーはすべてを読める（[decisions/0028](decisions/0028-bodies-through-api-and-api-keys.md)・[0032](decisions/0032-api-access-by-role.md)・[0033](decisions/0033-every-key-reads-everything.md)）。読むチャンネルは `member` の人が見られるところだけ
- AI が書いた読み取りの理由（一文）は入れてよい。理由の中の仮名は `{user:ユーザーID}` に置き換えてから入れる（[decisions/0007](decisions/0007-share-reasons.md)）
- Neplector はどのコミュニティにも入る。サービスは、コミュニティが選んで入れるオプションで、サービス同士は依存しない（[decisions/0013](decisions/0013-services-are-optional-and-independent.md)）
- 1回の処理（取り込み → 読み取り → まとめ）が終わったら、設定したサービスのコマンドを順に動かせる（サービスの更新を続けて動かすため）。サービスごとに名前と時間の上限（既定10分）を持ち、起動できない・時間切れ・失敗の終了コードは、失敗として記録して次のサービスへ進む。失敗したサービスの名前は、ログの1行と運営者への DM に出す
- 開発者（`member` のロールを持つ人。ADR 0032）とコミュニティの人のサービスは、読み取り専用の API から取る。鍵は本人が `/neplector key` で作る期限なしの API キー（[decisions/0025](decisions/0025-data-api-for-developers.md)・[0028](decisions/0028-bodies-through-api-and-api-keys.md)）
- データの形（表と列）には版を付け、変えるときは版を上げて、変更点を文書に残す

### 除外と同意

- 本人がスラッシュコマンド（`/neplector optout`・`/neplector optin`）で外れる・戻る。返事は本人にだけ見える。運営者は設定で人を外せる（[decisions/0011](decisions/0011-optout-details.md)）
- 外れた人・削除されたアカウントの、本文・発言の台帳・読み取り・名簿・立てたスレッドの題名を消す。件数だけ残すこともしない（[decisions/0004](decisions/0004-consent-and-optout.md)・[0011](decisions/0011-optout-details.md)）
- 同意の告知のひな形を、手順書に入れる

### 保存の期限

- 会話の本文は、1年より前のものを毎日消す。期間は設定で短くできる（[decisions/0005](decisions/0005-keep-text-for-one-year.md)）

### サービスと Discord のやり取り（[decisions/0008](decisions/0008-one-bot-per-community.md)）

- bot のトークンは Neplector だけが持ち、サービスには渡さない
- サービスの投稿のための Webhook を作って渡せる
- サービスが使うスラッシュコマンドを、Neplector の bot が登録して受け、すぐ「処理中」と返してから、サービスに渡す（サービスはコマンドの合言葉で返事を書く）
- Discord でのログイン（OAuth2）のための、アプリの ID と client secret をサービスに渡せる

### 導入（[decisions/0008](decisions/0008-one-bot-per-community.md) 判断2）

- `neplector setup` が案内しながら設定する。人の手が要るのは、アプリを作る・トークンを貼る・権限のスイッチを2つオンにする・招待の URL を開く、の4つだけ
- 目安：はじめての運営者が、手順書を見ながら15分以内に、試しの実行まで終えられる

### 運用

- 1つの常駐プロセス（Discord の bot ＋ 時刻になったら処理）で動く。OS のタスクスケジューラに頼らない（導入を簡単にするため）
- 処理の結果（成功・失敗・費用）を、設定した Discord のチャンネルに1行で書ける。失敗は運営者の DM に知らせる
- PC が止まっていて回が飛んだら、3日分（6区切り）まで追いつく
- 費用の見積もりだけを出す試しの実行（AI を呼ばない）ができる

## 非機能要件

- **データの置き場所**：すべて、そのコミュニティの機械の中。作る側に送らない。外に出るのは、AI の API に渡す会話（仮名にしたもの）だけ
- **本文の扱い**：本文を読むのは、取り込み・AI に渡すとき・API で渡すとき・本文を消すときだけ。API で渡すのは、`member` のロールを持つ人のキーだけ（[decisions/0028](decisions/0028-bodies-through-api-and-api-keys.md)・[0033](decisions/0033-every-key-reads-everything.md)）
- **費用**：読み取りは Claude Haiku 5.5（1回の更新で数円以内を目安。実測して決める）。費用は各コミュニティの API キーで払う
- **動く環境**：本番は Linux（常駐は systemd で起こし直す）。開発と試しの実行は Windows でもできる。Python 3.11 以上（[decisions/0017](decisions/0017-production-on-linux.md)）
- **ライブラリ**：標準ライブラリを基本にする（SQLite も標準の `sqlite3`）。追加は AI 接続の `anthropic`、Discord とのやりとりの `discord.py`（[decisions/0046](decisions/0046-discord-py-for-discord-communication.md)）、バックアップの暗号化の `cryptography` だけ
- **テスト**：標準の `unittest`。ネットワークにも実際の Discord・AI にも触れない（通信の部分は差し替えられる形にする）。実データはテストにもコミットにも入れない
- **壊れにくさ**：書き込みはトランザクションで行い、途中で止まっても壊れない。サービスが読んでいる最中に書いても、読む側は壊れない
- **日時**：保存は UTC。人に見せるときだけ、コミュニティの設定のタイムゾーン（既定は JST）

## 未解決事項

1. （解決：bot は1つのコミュニティに1つ。サービスは bot を持たない。[decisions/0008](decisions/0008-one-bot-per-community.md)）
2. （解決：AI の読み取りの「理由」の文は、サービスに渡してよい。[decisions/0007](decisions/0007-share-reasons.md)）
3. （解決：残さない。台帳から完全に消す。[decisions/0011](decisions/0011-optout-details.md)）
4. （解決：`/neplector optout`・`optin`。bot の表示名は Neplector。[decisions/0011](decisions/0011-optout-details.md)）
5. **Haiku 5.5 の考える量（effort）と返事の上限**。実データで測って決める
6. **コミュニティの統計の計算（活動・返信の割合・偏りなど）を、Neplector の集計として持つか、サービスに任せるか**。Neptopia の `/neptopia stats` が使っている
7. **ほかのコミュニティへの配り方**（入れ方・アップデート・料金・利用規約）。最初の2つのコミュニティで動いてから決める
8. **告知し直す文面**（読む係の名前が Neptalyst から Neplector に変わるため。ボイスチャンネルの出入りを記録することも書き足す。[decisions/0014](decisions/0014-more-facts.md)）
