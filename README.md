# Neplector

Discord コミュニティの会話を記録して AI で読み取り、**どんなサービスでも作れる「コミュニティのデータ」**に整えて、API で渡す基盤です。
Neplector 自身は「何を見せるか」を持ちません。表彰・統計・同期・通知などのサービスは、この API を使って外に作ります（[ADR 0001](docs/decisions/0001-role-and-boundaries.md)）。

```
Discord ──(discord.py)──▶ Neplector ──▶ private.db（除外の一覧・取り込みの状態。Neplector だけが開く）
                             │     └──▶ shared.db（台帳・読み取りの結果・本文）──▶ API ──▶ サービス
                             └──▶ Anthropic API（仮名にした会話だけ）
```

- 1つの導入 = 1つのコミュニティ（複数のサーバーにまたがってよい。[ADR 0035](docs/decisions/0035-one-community-across-servers-and-sync.md)）
- 1つのコミュニティで本番稼働中。Linux の VM（Proxmox VE の上）で動いている（移した手順：[docs/design/cutover.md](docs/design/cutover.md)）

## 目的別の入口

| したいこと | 読むもの |
|---|---|
| API を使ってサービスや bot を作る | [work/neplector/developer_guide.md](work/neplector/developer_guide.md)（API の `/docs` でも同じものが読める） |
| このリポジトリのコードを読む・直す | この README の「初めて見ると戸惑う所」と「コードの地図」→ [docs/design/serve.md](docs/design/serve.md) の2 |
| なぜこうなっているかを知る | [docs/decisions/](docs/decisions/)（ADR。判断と、選ばなかった案の記録） |
| 表の中身を知る | [docs/design/data-model.md](docs/design/data-model.md) |
| 運用する（導入・切り替え・バックアップ） | [docs/design/api.md](docs/design/api.md)・[docs/design/cutover.md](docs/design/cutover.md)（機械そのもの＝Proxmox VE の土台と VM の枠は、別のプロジェクト NeoInfra が受け持つ） |
| いまの状況と次にやること | [docs/handoff.md](docs/handoff.md) の4 |

## 初めて見ると戸惑う所

### 1. アプリ本体は `work/` だけ。ほかのフォルダは開発の仕組みのもの

このリポジトリは、AI の開発チーム（teamNeo）で作っています。Claude が設計・作業の切り分け・レビューをし、ローカルの Qwen（Ollama）が実装の一部を担当します。

| フォルダ・ファイル | 中身 |
|---|---|
| `work/neplector/` | アプリ本体（Python のパッケージ） |
| `work/tests/` | テスト（`unittest`） |
| `work/experiments/` | AI の指示を決めるための実験（架空の会話だけ） |
| `docs/` | 企画・要件・設計・ADR。teamNeo の運用の文書（`conventions.md`・`direct-work.md`・`watchlist.md`・`reports/`）も入っている |
| `deploy/` | 本番（Linux・systemd）の設定と、機械を整えるスクリプト |
| `tasks/`・`config.yaml` | Qwen への作業依頼と、teamNeo の設定。アプリは使わない。実行の記録（`logs/`）は、公開しないリポジトリにだけ置いている |
| `CLAUDE.md` | Claude への作業の指示。公開しないリポジトリにだけ置いている |
| `data/`・`.env` | 設定・データベース・秘密の値。**Git の外**（`.gitignore`）。リポジトリには入っていない |

### 2. 文書は、やさしい日本語で書いている

発案者がプログラミングに詳しくないため、文書は専門用語を減らした日本語で書いています（例：REST の呼び出し →「頼みごと」、ゲートウェイのイベント →「知らせ」、アダプター →「変換係」）。
コードのコメントも同じ言葉を使っています。設計の判断は、すべて ADR（`docs/decisions/0001`〜）に理由つきで残しています。状態が「一部置き換え」「廃止」の ADR は、あとの ADR が上書きしています。

### 3. async ではなく、同期のコードとスレッドで動く

アプリの大部分は同期の Python です。discord.py（async）は、ゲートウェイのスレッドの中でだけ動かしています。

- **知らせ**（発言・リアクションなど）は、ゲートウェイのスレッドが辞書に変えて行列に入れ、知らせのスレッドが記録する
- **Discord への頼みごと**（発言の履歴の取り込みなど）は、ほかのスレッドから `DiscordRequests` に頼むと、ゲートウェイのイベントループに渡されて、時間を区切って答えを待つ
- **スラッシュコマンド**は discord.py の流儀（`app_commands.Group`・`DynamicItem`・`Modal`）で受け、DB の仕事だけをコマンド専用のスレッドに渡す（[ADR 0047](docs/decisions/0047-commands-the-discord-py-way.md)）

図と詳しい説明は [docs/design/serve.md](docs/design/serve.md) の2。

### 4. アプリの中のデータは、Discord が送ってくる JSON の形の辞書

`discord_shapes.py` が、discord.py の部品（`discord.Message` など）を、Discord の API が返す JSON と同じ形の辞書に**戻して**います。記録・読み取りのコードは、この辞書を読みます。

自前で Discord と通信していた頃に、記録・読み取りのコード（約8,700行）とテストがこの形で書かれていて、discord.py に移すときに作り直さなかったためです（[ADR 0046](docs/decisions/0046-discord-py-for-discord-communication.md) 判断1・2）。変換を1か所にまとめているので、知らせで来ても頼みごとで来ても同じ形になります。

### 5. Discord とは、discord.py の公開の使い方だけで話す

Discord の API を直接呼ぶコードはありません。discord.py の内部向けの部品（`discord.http.HTTPClient` など）も使いません。Discord と話すのは次のファイルだけです：
`bot.py`・`bot_client.py`・`discord_requests.py`・`discord_shapes.py`・`command_desk.py`・`key_desk.py`（役目は [serve.md](docs/design/serve.md) の2「Discord との境目」）。

### 6. 標準ライブラリが中心

外から入れるパッケージは3つだけです（[requirements.txt](requirements.txt)）：`anthropic`（AI）、`discord.py`（Discord）、`cryptography`（バックアップの暗号化）。
データベースは SQLite（`sqlite3`）、設定は TOML（`tomllib`）、API のサーバーは `http.server` です。

### 7. データベースが2つあり、守る約束がある

- `private.db`：除外した人の一覧・取り込みの状態など。**Neplector しか開かない**
- `shared.db`：台帳（誰がいつどこで話したか）・読み取りの結果・本文。サービスは API からだけ読む

コードを変えるときに破ってはいけない約束（[CLAUDE.md](CLAUDE.md) の「このプロジェクトの約束」）：

- **Neplector はサービスを知らない**。特定のサービスの言葉や都合を、コードにも AI への指示にも入れない
- **外れた人（`/neplector optout`）のデータは、サービスに渡すどこにも出さない**。外れた時点で記録を消し、サービスにも「忘れて」と伝える
- **本文は API の `/v1/texts` だけが返す**。設定の日（告知のあと）から。キーを作れるのは、決めたロールを持つ人だけ
- **実際の会話を、テスト・コミット・タスクの文に入れない**。テストは架空の会話で書く

### 8. 開発は Windows、本番は Linux

開発は Windows でしています。本番は、2026-11-16 から Debian 13 の機械で動いています（systemd。設定は `deploy/`、移した手順とふだんの操作は [docs/design/cutover.md](docs/design/cutover.md)。[ADR 0017](docs/decisions/0017-production-on-linux.md)・[0038](docs/decisions/0038-production-on-ideapad-and-kernel-gate.md)）。それまでは運営者の Windows の PC で動かしていました。
Windows だけのもの（`.cmd`・タスクスケジューラ）は、つなぎか開発用です。

## コードの地図（`work/neplector/`）

| まとまり | ファイル |
|---|---|
| 入口 | `cli.py`（`python -m neplector <コマンド>`）・`serve.py`（常駐。スレッドと時刻の仕事）・`cycle.py`（30分ごとの処理）・`schedule.py`（いつ何をするか） |
| Discord との境目 | `bot.py`・`bot_client.py`・`discord_requests.py`・`discord_shapes.py`・`command_desk.py`・`key_desk.py` |
| 記録（台帳） | `gateway_events.py`（知らせの振り分け）・`live_messages.py`・`fetch.py`・`collector.py`・`category_reading.py`・`ledger.py`・`changes.py`（変更の記録）・`members.py`・`events.py`・`polls.py`・`voice.py`・`reaction_times.py`・`server_facts.py` |
| AI の読み取り | `conversation_reader.py`・`conversations.py`・`thread_loader.py`・`preprocess.py`（除外と仮名）・`transcript.py`・`labeling.py`・`labeling_prompt.py`・`reading.py`・`reading_store.py`・`scene.py`・`topics.py`・`topic_step.py`・`reply_reader.py`・`reply_links.py`・`llm.py` |
| 外れる・消す | `commands.py`（optout・optin）・`purge.py`・`forget.py`・`private_state.py` |
| API | `api.py`・`api_keys.py`・`api_guard.py`（見張り）・`developer_guide.md`（開発者向けの説明） |
| そのほか | `db.py`（表の定義）・`config.py`・`env.py`・`models.py`・`daily_stats.py`・`backup.py`・`activity_log.py` |

## 動かす

Python 3.13 以上。`work/` で動かします。

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt          # Windows は .venv\Scripts\pip
cd work
../.venv/bin/python -m unittest discover -s tests  # テスト（ネットワークにも Discord にも AI にもつながない）
```

実際に動かすには、プロジェクトの一番上に `data/neplector.toml`（コミュニティの設定）と `.env`（秘密の値）が要ります。

```toml
# data/neplector.toml（いちばん小さい形。項目の全部は work/neplector/config.py）
guild_id = "サーバーの ID"
channel_ids = ["読むチャンネルの ID"]
slash_commands = true      # /neplector のコマンド（optout・optin・key）を使うとき
```

```bash
# .env（コミットしない）
DISCORD_BOT_TOKEN=…
ANTHROPIC_API_KEY=…
NEPLECTOR_BACKUP_KEY=…   # バックアップを使うときだけ。neplector backup-key で作る
```

Discord の bot には、Developer Portal で **Message Content** と **Server Members** の intent の許可が要ります（[serve.md](docs/design/serve.md) の2「ゲートウェイの intents」）。

主なコマンド（`cd work` のあと、`python -m neplector <コマンド> --help` で詳しく）：

| コマンド | すること |
|---|---|
| `serve` | 常駐する。知らせの記録・30分ごとの処理・スラッシュコマンド |
| `cycle` | 1回の処理（取り込み → 読み取り → 集計）を今すぐ |
| `api` | データの API を動かす（同じ機械の中からだけ） |
| `members` | メンバー・ロール・イベントを今すぐ記録する |
| `backup`・`restore` | 暗号化した写しを Discord（と、設定の `backup_dir` のフォルダ）に置く・取り出す（フォルダからは `restore --from`） |
| `backfill` | 過去の取り込みを頼む（動いている `serve` が行う） |
| `key` | API のキーを作る・並べる・止める・消す |

## 用語

| 言葉 | 意味 |
|---|---|
| 台帳 | 本文を含まない、発言の事実の記録（誰が・いつ・どこで・誰に返信） |
| 読み取り・印 | AI が会話を読んで付けたもの（質問・答え・感謝・提案などの発言の印、会話の話題・空気） |
| 知らせ | Discord のゲートウェイから届くイベント |
| 頼みごと | Discord への REST の呼び出し |
| 外れる | `/neplector optout`。その人の記録を消し、以後は記録しない |
| 告知 | コミュニティに出した、記録と本文の扱いのお知らせ。本文はこの日から API で渡す |

## ライセンス

[GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0）。理由は [ADR 0060](docs/decisions/0060-license-agpl-3.md)。
改造したものを動かすときは、使う人にそのコードの場所を示してください。開発者向けの説明の12に URL の行があるので、そこを書き換えるのがいちばん手軽です。
Neplector の API を呼ぶだけのサービスには及ばないので、サービスのライセンスは自由に決められます。
開発者向けの説明（[work/neplector/developer_guide.md](work/neplector/developer_guide.md)、API の `/docs`）にある例のプログラムは、MIT ライセンスでも使えます。

Copyright (C) 2026 Neptunity
