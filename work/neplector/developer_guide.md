# Neplector API の使い方

コミュニティの会話から作ったデータを読むための API です。サービスや bot を作る人向けに書いています。

Neplector は記録して整理するところまでで、**何を作るかはあなたが決めます**。同期・検索・統計・通知など、データがあれば作れるものは、Neplector の外に自由に作れます。

## 1. はじめる

1. Discord で `/neplector key` を打ち、キーを作ります（`member` のロールが要ります）。キーが表示されるのは1回だけです
2. 問い合わせにキーを付けます

```
curl -H "Authorization: Bearer npk_あなたのキー" https://住所/v1/meta
```

住所は `/neplector key` の画面に出ています。答えはすべて JSON で、問い合わせはすべて GET です（**API は読むだけで、Discord に投稿はしません**）。

サービスごとにキーを分けてください。漏れたときに、そのキーだけ消せます。

## 2. 守ってほしいこと

- **もらったデータを、ほかの人に渡さない**
- **要る分だけ取る。要らなくなったら消す**
- **会話の本文を貯めない**。毎回 API から取ります。自分の手元に残してよいのは、自分で作ったまとめと ID（発言の ID、同期の元と写しの対応など）です。例外は、Discord の発言を自分のサービスの画面に投稿として写す同期で、運営者と決めたものだけです。そのときも、写しを分析や検索のために別に貯めず、Discord での編集・削除に合わせ、忘れるものの一覧で写しからも消します（ADR 0062）
- **データを持つなら、忘れるものの一覧を30日に1回は見て、自分の分から消す**（6）
- **キーを人に渡さない。GitHub などに上げない**
- **サービスの bot には、会話のチャンネルを見る権限を付けない**。見えると、外れた人の発言まで届くからです。どうしても要るとき（同期でリアクションを付けるなど）は、運営者に相談してください。認めるのは、そのチャンネルだけに付け、特権の `MESSAGE_CONTENT` を有効にせず、Discord の知らせ（ゲートウェイ）で発言を受け取らない作りのときです（ADR 0062）

外れた人のデータは、API のどこにも出ません。自分で除外する必要はありません。

## 3. 最初の一歩：新しい発言を受け取る

**ほとんどのサービスは、これだけで作れます。** 変わったことを番号の続きから受け取り、中身を取りに行きます。

```python
import json
import urllib.error
import urllib.request

BASE = "https://住所"
KEY = "npk_あなたのキー"      # 本当は環境変数などに置く


def get(path):
    request = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {KEY}"})
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def run(after, handle):
    """after の続きから、ずっと受け取る。next_after は自分で保存しておくと、止まっても続きから読める。"""
    while True:
        body = get(f"/v1/changes?after={after}&limit=500&wait=30")
        ids = sorted({row["message_id"] for row in body["changes"] if row["kind"] == "message.create" and row["counted"] == 1})
        messages = {}
        for start in range(0, len(ids), 100):
            part = get("/v1/messages?ids=" + ",".join(ids[start:start + 100]))
            messages.update({item["message_id"]: item for item in part["messages"]})
        for row in body["changes"]:
            handle(row, messages.get(row["message_id"]))
        after = body["next_after"]
```

`after` に `0` を渡すと、残っている記録（30日分）の最初から流れます。**これから先だけが欲しいときは**、`/v1/changes?limit=1` の答えの `last_seq` を `after` に渡してください。

## 4. 窓口の一覧

| 窓口 | 返すもの |
|---|---|
| `/v1/meta` | 全体の情報と、読める表の名前 |
| `/v1/tables` | 読める表と、その列 |
| `/v1/tables/<表の名前>` | 表の行（8） |
| `/v1/changes?after=&limit=&wait=` | 変わったこと（5） |
| `/v1/messages?ids=` | 発言1つに関わるものをまとめて（7） |
| `/v1/texts?ids=` | 本文と、画像を読んだ結果だけ（一度に100個まで。7の終わり） |
| `/v1/forget?after=&limit=` | 忘れるもの（6） |

答えの番号：

| 番号 | 意味 | どうするか |
|---|---|---|
| 200 | うまくいった | |
| 400 | 問い合わせの書き方が違う | `error` の理由を読む |
| 401 | キーが無い・違う・消された | キーを確かめる |
| 403 | `member` のロールが無い、または本文がまだ開いていない | 運営者に聞く |
| 404 | 窓口や表が無い | |
| 429 | 新着を同時に待ちすぎ（1人5個まで）、または運営者がキーの持ち主を止めている | 前の問い合わせが終わってから送る。続くなら運営者に聞く |
| 503 | 今は読めない（本体の再起動中など） | `Retry-After` の秒数だけ待って、やり直す |

**503 と通信の失敗は必ず起きます。** やり直すように作ってください。次の番号から読み直せば、取りこぼしません。

## 5. 変わったこと

```
/v1/changes?after=120&limit=500&wait=30
→ {"changes": [{"seq": 121, "at": "…", "kind": "message.create", "message_id": "…", "thread_id": "…", "channel_id": "…",
                "user_id": "…", "emoji": null, "counted": 1, "burst": null, "answer_id": null, "event_id": null}],
   "next_after": 121, "first_seq": 40, "last_seq": 500}
```

- `wait`（最大60秒）：新着が無ければ、届くまで待ってから返します。答えが来たらすぐ次を問い合わせると、ほぼ即時に受け取れます
- `after` が `first_seq` より2つ以上前なら、読めなかった分があります（**30日で消えます**）。`last_seq` は今いちばん新しい番号です
- 本文は入っていません。`/v1/messages` で取ります
- `at` は Neplector が知った時刻です。発言の時刻は `created_at` を見ます。止まっていた分は、2つが大きく離れます
- ふだんは、発言やスレッドができた1秒ほどあとに届きます。ただ、Discord からの知らせを Neplector が取りこぼすことがあり、そのときは**次の1回の処理（最大30分）で遅れて届きます**。
  「すぐ来なかったら無い」と決めつけず、遅れて届く `message.create`・`thread.create` も受け取れるように作ってください（遅れは `at` と `created_at` の差で分かります）。取りこぼしは Neplector の運営者に知らせが届き、直します
- 消された発言は「消えた」の行だけが残ります

| `kind` | 起きたこと | 主な列 |
|---|---|---|
| `message.create` | 発言が増えた。**過去の取り込みでも来る** | `message_id`・`user_id`・`counted` |
| `message.update` | 編集・ピン留めなど | `message_id` |
| `message.delete` | 消された | `message_id` |
| `reaction.add` | リアクションが付いた | `message_id`・`user_id`・`emoji`・`burst` |
| `reaction.remove` | 外された。誰のものか消えたときは `user_id` が空 | `message_id`・`user_id`・`emoji` |
| `reaction.clear` | まとめて消された。`emoji` が空なら全部 | `message_id`・`emoji` |
| `poll.vote.add` | 票が入った | `message_id`・`user_id`・`answer_id` |
| `poll.vote.remove` | 票が外された | `message_id`・`user_id`・`answer_id` |
| `reply.set` | どの発言への返事かが決まった | `message_id` |
| `thread.create` | スレッドができた | `thread_id`・`channel_id` |
| `thread.update` | 題名・タグ・アーカイブ・ロックが変わった | `thread_id` |
| `thread.delete` | 消された | `thread_id` |
| `channel.create` | 読み始めた（新しいチャンネルなど） | `channel_id` |
| `channel.update` | 名前・カテゴリ・タグの一覧が変わった | `channel_id` |
| `channel.stop` | 読むのをやめた。記録は残る | `channel_id` |
| `channel.delete` | 消された | `channel_id` |
| `event.create` | Discord のイベントができた | `event_id` |
| `event.update` | 変わった | `event_id` |
| `voice.join` | ボイスに入った | `user_id`・`channel_id` |
| `voice.leave` | ボイスから出た | `user_id`・`channel_id` |

`counted` は発言の行だけで、`1` が人の発言、`0` は bot や Webhook やシステムのメッセージです。ただし、運営者が登録したサービスの Webhook の投稿で、名前の末尾に `<Discord のユーザーID>` があるものは、その人の発言として `1` になり、`user_id` もその人です（9「同期を作るときの覚え書き」）。**自分の投稿を受け取って流し直さないように**、`counted` が `0` の行と、自分の Webhook の投稿（`webhook_id`）は無視してください。

## 6. 忘れるもの

データを手元に持つサービスは、外れた人や消された発言を消す必要があります。

```
/v1/forget?after=0&limit=500
→ {"forget": [{"seq": 1, "kind": "user", "id": "…", "queued_at": "…"}], "next_after": 1}
```

`kind` は `user`（その人のデータを全部消す）・`message`・`thread` です。同じ ID が2回来ても、知らない ID が来ても困らないように作ってください。**30日より古い分は消えます**。データを持たないサービスは、見なくて構いません。

## 7. 発言をまとめて取る

```
/v1/messages?ids=123,456
```

一度に100個までです。無い発言（外れた人・消された発言）は答えに入りません。

| 項目 | 中身 |
|---|---|
| `message_id`・`thread_id`・`channel_id`・`guild_id`・`author_id`・`created_at`・`edited_at` | 発言の基本 |
| `content` | 本文。開く前と、本文の無い発言（bot の投稿など）は `null` |
| `reply_to_id` | 返信ボタンの宛先 |
| `reply` | 応答先。`kind` は `new`・`continuation`（連投）・`reply`・`unknown`、`parent_id` は受けた発言、`source` は `button`（事実）か `ai`（推定） |
| `flags` | Discord の印。`4` リンクの展開を隠す・`4096` サイレント・`8192` ボイスメッセージ |
| `webhook_id` | Webhook の投稿なら、その ID（書いた人の発言として数えた投稿にも付く） |
| `attachments` | 添付。`url`・`size`・`kind`・`extension`・`filename`・`title`（ファイル名と元の名前。本文と同じく、開く前と bot の投稿は `null`）・`width`・`height`・`duration_secs`・`spoiler`・`from_forward`・`image_text`・`image_description`（画像に写っている文字と、何が写っているかの説明。AI が読んだもので、間違いがあります。本文と同じく、開く前と、まだ読んでいない画像は `null`） |
| `links`・`mentions`・`stickers` | リンク・呼んだ相手・スタンプ |
| `reactions` | 誰がどの絵文字を付けたか。`emoji`・`user_id`・`burst` |
| `forward` | 転送なら、元の場所と時刻と中身の文（`content`）。元の発言者は分かりません |
| `poll` | 投票。`question`・`expires_at`・`multiselect`・`answers`・`votes`。問いと選択肢の文（`question`・`answers` の `text`）は、本文と同じく1年で消え、空の文字になります（票・絵文字は残ります） |

送り直すときの名前は、`title`（拡張子なしの元の名前。日本語などはここにだけ残ります）があればそれに `extension` を付け、無ければ `filename` を使ってください。`filename` と `url` の名前からは、Discord が日本語などを落としています。**添付の `url` には期限があります**。`url_at` が取った時刻で、古い発言の URL は切れていることがあります。受け取ったらすぐ使ってください。ファイル自体とファイル名は記録していません。

本文だけが要るときは `/v1/texts?ids=123,456` が軽く済みます。答えは `{"texts": [{"message_id", "content", "edited_at", "images": [{"attachment_id", "text", "description"}]}]}` です。文字の無い発言でも、画像を読んだ結果があれば入ります（そのとき `content` は `null`）。画像は、読み直したものはいちばん新しい1回だけです。

## 8. 表を読む

```
/v1/tables/messages?author_id=123&created_at.gte=2026-11-01&created_at.lt=2026-11-02&limit=1000
```

- 絞り込み：`<列>=<値>`。`.gte`（以上）・`.gt`・`.lte`（以下）・`.lt` も使えます
- ページ：`limit`（最大5000）と `offset`。答えの `next_offset` が空でなければ、続きがあります
- 日時は UTC の文字列です。人は `user_id`、発言は `message_id` で覚えてください。**表示名は変わります**
- 読み取りの番号（`reading_id`）は読み直すと変わるので、覚えないでください

主な表（全部は `/v1/tables` で見られます）：

| 表 | 中身 |
|---|---|
| `servers`・`channels`・`categories`・`threads` | サーバー・チャンネル・カテゴリ・スレッド |
| `conversation_pairs` | 別のサーバーにある、同じ会話のチャンネル・スレッドの組（同期でできたもの）。同じ `pair_id` のものを1つとして数えられます |
| `messages`・`reactions`・`attachment_files`・`links`・`mentions` | 発言とその周り |
| `polls`・`poll_answers`・`poll_votes` | 投票 |
| `emojis`・`forum_tags` | カスタム絵文字・フォーラムのタグ |
| `members`・`member_servers`・`roles`・`role_periods`・`membership_periods` | 名簿とロール。サーバーごとの名前は `member_servers` |
| `voice_sessions`・`voice_channels`・`scheduled_events`・`event_interests` | ボイスの出入りとチャンネルの名前・イベント |
| `current_labels`・`current_topics` | AI が読んだ印と話題（最後の読み取り） |
| `image_readings` | AI が画像を読んだ1回ごとの種類（`kind`：`photo`・`screenshot`・`illustration`・`document`・`other`）。読み直すと行が増えます。いちばん大きい `image_reading_id` が最新 |
| `reply_links` | 応答先 |
| `daily_stats`・`daily_labels` | 日ごと・人ごとの数 |
| `listening_periods` | 記録できていた期間。この外の時間は「無かった」ではなく「分からない」 |

Neplector が読み終わった範囲は `/v1/meta` の `read_through` で分かります。AI の読み取りを使うサービスは、この時刻より前を使ってください。

## 9. 同期を作るときの覚え書き

Discord の機能ごとの制約です。**使えるのは Webhook と、自分の bot です。**

| したいこと | やり方 |
|---|---|
| 発言者の名前とアイコン | Webhook の `username`・`avatar_url` に、`member_servers` の値を入れる |
| 画像・動画 | `url` から取って送り直す。**`spoiler` が `1` なら、隠して送る**（ファイル名を `SPOILER_` で始める） |
| サイレント | `flags` の `4096` を Webhook の `flags` に写す |
| 返信 | Webhook には返信の機能がありません。引用とリンクで表します |
| リアクション | 自分の bot が同じ絵文字を付ける。bot は1つの絵文字に1回なので、人数は同じになりません。全員が外したら、`reactions` を見て bot の分も外します |
| カスタム絵文字 | **同じ画像でも、サーバーごとに ID が違います**。`emojis` で、相手のサーバーの同じ名前のものを探します |
| 投票 | Webhook で両方に作れます（`poll`）が、bot は投票できず、作った後は編集できません。票はそれぞれに入るので、合計は `poll_votes` を数えて別の発言に書きます |
| スタンプ | Webhook には送れません。画像として貼ります |
| フォーラム | Webhook の `thread_name`・`applied_tags`。タグは `forum_tags` の名前で対応させます |
| 同期しないチャンネルへのリンク | 本文の `discord.com/channels/…` と `<#ID>` を、自分で判断します |
| 止まっていた分 | `changes` の続きから読めば流れます。`created_at` と今を比べて、遅れた印を付けられます |

同期でできた相手のチャンネル・スレッドの対応は、`conversation_pairs` で分かります（Neplector が同じ名前・題名で組にしたもの）。

輪にならないように、自分の Webhook の投稿（`webhook_id`）と `counted` が `0` の発言は流し直さないでください。bot のリアクションは Neplector に記録されないので、輪になりません。

Discord の外（自分のサービスの画面）で書かれた発言を Webhook で Discord に書くときは、元の発言が Discord のどこにも無いので、そのままでは書いた人の発言として数えられません。数えてほしいときは、Webhook の `username` の**末尾**に `<書いた人の Discord のユーザーID>` を付け（例 `ありす<17〜20桁のユーザーID>`。表示名を切り詰めても、末尾の ID は必ず残す）、その Webhook の ID を運営者に伝えてください。運営者が登録すると、その Webhook の投稿は書いた人の発言として数えられ、外れた人の扱いも同じになります（ADR 0061）。末尾に ID が無い投稿は bot の発言のままです。

## 10. 量と記録

- すべての問い合わせは記録され、運営者が見られます（誰が・いつ・どの窓口・何件）。本文の中身は記録しません
- たくさん取ると、運営者に知らせが行きます（1時間に本文5,000件・10万行、1日に本文3万件・50万行）。止まりはしませんが、理由を聞かれることがあります
- 初めての場所からつないだときも、運営者に知らせが行きます

## 11. これからの変更

- `/v1` のあいだは、**列や窓口を足すことはあっても、消したり意味を変えたりしません**。知らない列や知らない `kind` は無視するように作ってください
- `/v1/meta` の `schema_version` で、データの形の版が分かります
- **足りないものがあれば、運営者に言ってください。** 「こういうサービスを作りたいが、このデータが無い」という要望で、Neplector は育ちます

## 12. 例のプログラムのライセンス

Neplector 本体は AGPL-3.0 です。ただし API を呼ぶだけのサービスには及ばないので、あなたのサービスのライセンスは自由に決められます。
Neplector のコードは https://github.com/Neptunity-git/Neplector にあります（改造して動かすときは、この行を、改造したコードの場所に書き換えてください）。

このページにある例のプログラムは、AGPL-3.0 に加えて **MIT ライセンスでも使えます**（Copyright (c) 2026 Neptunity）。写して、あなたのサービスに入れてかまいません。
