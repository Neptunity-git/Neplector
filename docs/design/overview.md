# 設計：Neplector の全体の作り（案）

> 2026-10-28 下書き。発案者と決めたことは [decisions/](../decisions/)、表の形は [data-model.md](data-model.md)。
> 「（案）」と書いた部分は、Claude の提案で、発案者の了承前。了承したら ADR にして、この印を外す。

## 1. 全体の形

```
                       ┌────────────────── そのコミュニティの機械 ──────────────────┐
Discord ─(REST・ゲートウェイ)─▶ Neplector ─▶ private.db（除外の一覧など。Neplector だけ）
     ▲                         │        └─▶ shared.db（共有：本文なし・除外済み）──読み取り専用──▶ サービス
     └─ 除外のコマンド ─────────┘                                                  （Neptopia、自動広報…）
                               └─▶ Anthropic API（仮名にした会話だけ。学習に使われない）
```

- **1つの導入 = 1つのコミュニティ**（[decisions/0001](../decisions/0001-role-and-boundaries.md) 判断2）
- データベースは2つのファイルに分ける（[ADR 0009](../decisions/0009-two-databases-one-process.md)）：
  - `private.db`：取り込みの進み具合・除外の一覧。**Neplector しか開かない**
  - `shared.db`：サービスに渡すものと、会話の本文（`texts`）。サービスは API からだけ読む。本文は、API が設定の日から返す（[ADR 0028](../decisions/0028-bodies-through-api-and-api-keys.md)）
- 保存には SQLite（1ファイルで動くデータベース。Python に最初から入っている `sqlite3`）を使う。
  WAL モード（書いている途中でも、ほかのプロセスが読める設定）にする

### なぜ2つのファイルに分けるか

1つのファイルで「サービスはこの表を読まない」と約束するだけだと、約束を破るコードを書けてしまう。
ファイルを分ければ、サービスに渡すのは `shared.db` の場所だけで済み、本文に触れる手段が無くなる。
バックアップも、`private.db` は1年分・`shared.db` は全期間、と扱いを分けられる。

## 2. 動き方：1つの常駐プロセス（ADR 0009）

`neplector serve` を1つ動かしておくと、次のことをする。OS のタスクスケジューラ（Windows）や cron（Linux）を設定しなくてよい（導入を簡単にするため）。

| いつ | 何をする |
|---|---|
| ずっと | Discord のゲートウェイ（つなぎっぱなしの通信）につなぎ、除外のコマンドを受ける。発言の削除・編集の知らせを受けて、すぐ反映する |
| 設定した時刻（既定 10時・22時） | 1回の処理（下の3）をする |
| 毎日1回（既定 4時） | 1年より前の本文を消す（[decisions/0005](../decisions/0005-keep-text-for-one-year.md)） |

- 止まっていて時刻を過ぎていたら、起動したときに追いつく（最大3日分）
- 手で1回だけ動かすコマンドも用意する：`neplector cycle`（1回の処理）、`neplector backfill`（過去の取り込み）、`neplector estimate`（費用の見積もりだけ）など

**Discord のゲートウェイの設定**：通知の種類（intents）は GUILD_MESSAGES（発言の削除・編集の知らせ）と GUILDS（スレッドの題名の変更・削除の知らせ）を使う。
本文を読む権限（MESSAGE_CONTENT）と、メンバーの一覧の権限（GUILD_MEMBERS）は、Discord の開発者ページでオンにする（Neptalyst と同じ）。

## 3. 1回の処理（サイクル）

1. **取り込み**：チャンネル・スレッドごとに、前回の続きから取り込む（`private.db` の進み具合を使う）。
   直近7日分は取り込み直して、届かなくなった発言（bot が止まっている間に消されたもの）を消す（ADR 0012 判断4）
2. **メンバーの記録**：サーバーのメンバーと参加日を記録する（変わったときだけ）
3. **除外の反映**：除外した人・削除されたアカウントの記録を消す（[decisions/0004](../decisions/0004-consent-and-optout.md)）
4. **読み取り**：スレッドごとに、まだ読んでいない発言から落ち着いた会話（2時間発言が無い。途切れない会話は24時間か100件で区切る）を選び、1つずつ AI で読む。どこまで読んだかは `private.db` の `read_cursors`（[decisions/0015](../decisions/0015-mission-and-reading-timing.md)・[0003](../decisions/0003-what-ai-reads.md) 判断2〜4）
5. **話題の名前の整理**：新しい名前があれば、似た名前をまとめる（[decisions/0006](../decisions/0006-topic-names.md)）
6. **共有の更新**：`shared.db` の台帳・名簿・読み取り・名前の表・日ごとの集計を、1つのトランザクションで書く
7. **処理の記録**：`shared.db` の `runs` に、終わった時刻・読んだ会話の数・AI の回数・費用を書く。`meta` に「この時刻より前の会話は、全部読み終わった」（`read_through`）を書く
8. **サービス**：（今は）設定の `after_cycle` に書いたサービスのコマンドを順に動かす。`neplector serve` ができたら、サービスごとに決めた時刻に動かす形に変える（ADR 0015 判断2）（例：Neptopia の更新）。Neplector はその中身を知らない。サービスは選んで入れるオプションで、互いに依存しない。1つが失敗・時間切れ（既定10分）でも、記録して次へ進む（[ADR 0013](../decisions/0013-services-are-optional-and-independent.md)）
9. **ログ**：結果を、設定した Discord のチャンネルに1行で書く。失敗は運営者の DM にも知らせる

途中で失敗したら、その段階から後は動かさず、`shared.db` は前回の状態のまま残す（サービスが半端なデータを読まないように）。

## 4. 窓口：サービスはどう読むか

- サービスには `shared.db` のパスだけを教える。サービスは読み取り専用で開く（`sqlite3.connect("file:...?mode=ro", uri=True)`）
- 表の形は [data-model.md](data-model.md) に書き、`meta` 表の `schema_version` で版を示す。列を足すだけなら版の小さい番号、
  列を消す・意味を変えるときは大きい番号を上げ、変更点を `docs/design/schema-changes.md` に残す
- よく使う問い合わせは「ビュー」（保存された問い合わせ。表のように読める）として用意する（例：最新の読み取りだけの印、日ごとの点数）
- 最初は SQL で読む形だけ。別の機械からサービスが読む必要が出たら、`shared.db` をそのまま返す HTTP の窓口をかぶせる（ADR を作る）
- Python で作るサービス向けに、読み取り用の小さな関数集（`neplector.share`）を用意してもよい（案。サービス側が SQL を書かずに済む）

**サービスが知らなくてよいこと**：誰が除外したか（名簿に載っていない人＝対象外として扱えばよい）、本文、AI に渡した仮名。

## 4.5 サービスと Discord のやり取り（[decisions/0008](../decisions/0008-one-bot-per-community.md)）

サービスは bot を持たない。bot のトークンは Neplector だけが持つ。

- **投稿**：Neplector が、サービスごとの Webhook を作り、URL をサービスに渡す（設定）。サービスはその URL に投稿する
- **コマンド**：設定に、サービスごとのコマンドの定義と、渡し先（サービスが自分の機械の中で待つ URL。例 `http://127.0.0.1:8100/discord`）を書く。
  Neplector は、そのコマンドを Discord に登録し、押されたらすぐ「処理中」（deferred）と返してから、中身をそのまま渡し先に送る。
  サービスは、中身に入っているコマンドの合言葉（interaction token。15分有効）で、Discord に返事を書く。Neplector はコマンドの意味を知らない
- **ログイン**：サービスが Discord でのログインを使うときは、Neplector のアプリの ID と client secret を設定で渡す

## 5. 設定と秘密の値

- `data/neplector.toml`（コミュニティごとの設定。TOML は人が書きやすい設定ファイルの形式で、Python 3.11 の `tomllib` で読める。ADR 0012 判断2）：
  サーバーの ID、読むチャンネル、タイムゾーン、処理の時刻、本文の保存日数、ログのチャンネル、運営者の ID、運営者が外す人、`after_cycle`（サービスごとに `name`・`command`・`timeout_minutes`）、使うモデル
- `.env`：`DISCORD_BOT_TOKEN`、`ANTHROPIC_API_KEY`、`NEPLECTOR_BACKUP_KEY`（バックアップの鍵。PC の外にも保管する。ADR 0021）。コミットしない。Qwen の作業場所にも入れない

## 6. コードの置き場所（案）

```
work/
  neplector/
    __main__.py, cli.py     コマンド（serve・cycle・backfill・estimate・optout・import-neptalyst）
    discord/                Discord の REST とゲートウェイ（Neptalyst の discord_client.py・bot.py を元に）
    ingest/                 取り込み・削除と編集への追従・メンバーの記録（collector.py を元に）
    read/                   前処理・会話の文章化・AI への依頼と返事の確かめ・話題の名前の整理
                            （preprocess.py・transcript.py・judge.py・scene.py・topics.py を元に）
    store/                  private.db と shared.db の読み書き・保存の期限・除外の削除
    share/                  サービス向けの読み取り用の関数（案）
    schedule.py             時刻の計算・追いつき（tick.py を元に）
  tests/
data/                       private.db・shared.db・neplector.toml・logs（コミットしない）
```

Neptalyst から持ってくるコードの対応は [handoff.md](../handoff.md) の表。

## 7. Neptalyst からの移り方

1. **取り込み**：Neptalyst の `data/` から、会話（`snapshot.json`）・判定と場面（`judgments.jsonl`）・話題の別名（`topic_aliases.json`）・
   除外（`opted_out.json`）・アイコン（`avatars.json`）・メンバーの記録（`members.jsonl`）を、`neplector import-neptalyst` で取り込む。
   古い読み取りは、モデル `claude-haiku-4-5`・指示の版 `neptalyst` として記録する。
   古い判定には、「誰への感謝か」「どの質問への回答か」が無いので、空のままにする
2. **同じ結果が出るか**：Neptopia を `shared.db` から動くように直し、時刻を固定して、今の Neptalyst の町・表彰・統計と比べる。
   違いが出たら、1つずつ理由を確かめる（消された発言を消した・除外を強めた、などの意図した違いと、間違いを分ける）
3. **Haiku 5.5 の確かめ**：過去の1週間（14区切り）を、Haiku 5.5 と新しい指示で読み直し、古い読み取りと比べる
   （印の数・話題の名前・空気）。費用は数十円の見込み
4. **切り替え**：Neplector を常駐させ、Neptalyst の取り込みと判定を止め、Neptopia を Neplector の `after_cycle` から動かす。
   コミュニティに告知し直す（読む係の名前が変わるため）
