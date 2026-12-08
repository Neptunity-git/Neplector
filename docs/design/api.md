# データの API の使い方

Neplector が集めて読んだもの（`shared.db`）を、サービスと開発者が読むための窓口（ADR 0025・0026・0028・0031・0032・0033）。
表の中身は [data-model.md](data-model.md)、サービスを作るときの約束は [services.md](services.md)。

> **開発者向けの説明は `work/neplector/developer_guide.md`**（API が `/docs` で返す。ADR 0044）。このファイルは運営者と Neplector を作る人向け。窓口や変わったことの種類を変えたら、両方を直す（テストが、ずれを見つける）。
>
> **今は、Neplector と同じ機械の中（`http://127.0.0.1:8787`）からだけつながる**（0026 判断8 の1）。
> 外から使えるようにするのは、機械を Linux に移してから（Cloudflare Tunnel。0026 判断4）。

## 1. 使えるようになるまで（運営者）

1. `data/neplector.toml` に、API に入れるロールを書く。**どれかのサーバーで、この名前のロールを今持っている人だけ**が、キーを作れて API に入れる（ADR 0032・0035 判断5。名前は完全に同じにする）。
   ロールの記録は30分ごとなので、ロールを付けた・外したことが効くまで、最大30分ほどかかる（すぐ効かせたいときは `neplector members` を1回打つ）。
   入れたキーは、すべての表・印の理由の文・忘れるものの一覧を読める。キーごと・人ごとの許可は無い（ADR 0033）：

   ```toml
   [api]
   port = 8787              # 省略すると 8787
   role = "member"          # 入れるロールの名前。無ければ誰も入れない
   ```

2. キーを作る。**本人が `/neplector key` で作る**（ボタンと入力欄の画面。自分にだけ見える。ADR 0028 判断4・0043）。設定の `public_url` を書くまでは「準備中」と答え、運営者にだけ画面が出る：

   ```toml
   [api]
   public_url = "https://api.example.com"    # 外から使う住所。書くと、全員に画面が出る
   docs_url = "https://…"                    # 別の場所に説明を置くときだけ（書かなければ public_url の /docs）
   ```

   機械の上で作るときは（`work` フォルダで。持ち主がロールを持っていないと作れない）、キーは1回だけ表示される：

   ```
   ..\.venv\Scripts\python.exe -m neplector key new --user 123456789012345678 --label "Neptopia 本番"
   ..\.venv\Scripts\python.exe -m neplector key list
   ..\.venv\Scripts\python.exe -m neplector key label <先頭7文字> "新しいラベル"
   ..\.venv\Scripts\python.exe -m neplector key delete <先頭7文字>
   ```

3. API を動かす：`powershell -ExecutionPolicy Bypass -File scripts\install-api.ps1`（タスクスケジューラに「Neplector\api」を登録して起動する）。
   試しに動かすだけなら、`work` フォルダで `..\.venv\Scripts\python.exe -m neplector api`（Ctrl+C で止める）

設定を変えたら、API を動かし直す（タスクスケジューラで「Neplector\api」を終了すると、5分以内に起き直す）。キーの作成・削除は、動かし直さなくても次の問い合わせから効く。

## 2. 問い合わせ方

すべて GET。キーは `Authorization` の見出しで渡す。答えは JSON。

```
curl -H "Authorization: Bearer npk_…" http://127.0.0.1:8787/v1/meta
```

| 窓口 | 返すもの |
|---|---|
| `/v1/meta` | `meta` の表（`read_through`：この時刻より前の会話は読み終わった、など）と、読める表の名前 |
| `/v1/tables` | 読める表とビュー、その列 |
| `/v1/tables/<名前>` | その表の行（下の3） |
| `/v1/forget?after=<番号>` | 忘れるもの（下の4） |
| `/v1/changes?after=<番号>&wait=<秒>` | 変わったこと（下の7） |
| `/v1/texts?ids=<発言,発言>` | 発言の本文（下の8。告知のあとの設定の日から） |
| `/v1/messages?ids=<発言,発言>` | 発言1つに関わるものをまとめて（下の10） |

## 3. 表の行の取り方

```
/v1/tables/messages?author_id=123&created_at.gte=2026-11-01&created_at.lt=2026-11-02&limit=1000
```

- 絞り込み：`<列>=<値>`（等しい）、`<列>.gte=`（以上）・`.gt=`（より大きい）・`.lte=`（以下）・`.lt=`（より小さい）。いくつ書いてもよい（全部に合う行）
- 日時は UTC の ISO 8601 の文字列で、文字列として比べる（`2026-11-01` は `2026-11-01T00:00:00+00:00` より前）
- ページ：`limit`（既定 1000・最大 5000）と `offset`。答えの `next_offset` が `null` でなければ、続きがある
- 答えの形：

  ```json
  {"table": "messages", "columns": ["message_id", "..."], "rows": [{"message_id": "...", "...": "..."}], "next_offset": 1000}
  ```

- 並びは、表は入れた順、ビューは列の順。続けて取るあいだにデータが増えると、ずれることがある。期間で絞って取ると確実
- 印は `current_labels` のような「最後の読み取り」のビューを使う。覚えるときは `message_id`・`user_id` で（[services.md](services.md) の3）

## 4. 忘れるもの

自分でデータ（表彰の記録など）を持つサービスは、外れた人・消された発言とスレッドを、自分のデータから消す（ADR 0019 判断4・0026 判断3）。

```
/v1/forget?after=0&limit=500
→ {"forget": [{"seq": 1, "kind": "user", "id": "...", "queued_at": "..."}, ...], "next_after": 1}
```

- `kind`：`user`（その人が外れた。その人のデータを全部消す）・`message`（その発言が消された）・`thread`（そのスレッドが消された）
- 次は `after` に `next_after` を入れて、前回の続きから取る。最後に取った番号は、サービスが自分で覚えておく
- **30日より古いものは消える**。少なくとも30日に1回は取りに来る
- 同じ ID が2回来ても、知らない ID が来ても困らないように作る（無ければ何もしない）

## 5. 答えの番号

| 番号 | 意味 |
|---|---|
| 200 | うまくいった |
| 400 | 問い合わせの書き方が違う（知らない列・`limit` の範囲など）。`error` に理由 |
| 401 | キーが無い・違う・消された |
| 403 | 持ち主が今はロールを持っていない（外された・抜けた・外れた） |
| 404 | 窓口・表が無い |
| 429 | 運営者がキーの持ち主を止めている（下の9。運営者に伝える）か、新着を同時に待ちすぎ（1人5個まで。前の問い合わせが終わってから送る） |
| 503 | 今はデータを読めない。本体の止まっているあいだなど。`Retry-After` の秒数だけ待って、もう一度試す |

## 6. 記録

問い合わせはすべて `data/logs/api-access.jsonl` に残る（時刻・キーの先頭7文字・持ち主・窓口・答えの番号・行の数・本文の件数・場所のまとまり。キーそのものと IP アドレスそのものは残さない）。
`neplector key list` の「最後に使った日」は、ここから数える。

## 7. 変わったこと（ADR 0036）

発言・リアクション・スレッド・応答先で変わったことを、起きた順に番号付きで受け取る。

```
/v1/changes?after=120&limit=500&wait=30
→ {"changes": [{"seq": 121, "at": "…", "kind": "message.create", "message_id": "…", "thread_id": "…", "channel_id": "…", "user_id": "…", "emoji": null, "counted": 1, "burst": null, "answer_id": null, "event_id": null}],
   "next_after": 121, "first_seq": 40, "last_seq": 500}
```

- 次は `after` に `next_after` を入れる。最後に取った番号は、サービスが自分で覚えておく。止まっていた分も、続きから順に受け取れる
- `last_seq`：今いちばん新しい番号。これから先だけが欲しいサービスは、最初にこれを `after` にする（ADR 0044。同期は、始める前の発言を流さない。ADR 0035 判断6）
- `wait`（最大60秒）：新着が無ければ、届くまで待ってから返す。リアルタイムに受け取りたいときは、返事が来たらすぐ次を問い合わせる
- `kind`：`message.create`・`message.update`・`message.delete`・`reaction.add`・`reaction.remove`・`reaction.clear`・`thread.create`・`thread.update`・`thread.delete`・`reply.set`・`poll.vote.add`・`poll.vote.remove`・`channel.create`（読み始めた）・`channel.update`・`channel.stop`（読むのをやめた。記録は残る）・`channel.delete`・`event.create`・`event.update`・`voice.join`・`voice.leave`
- `counted`：発言の行だけ。`0` は bot や Webhook の投稿
- `burst`：リアクションの行だけ。`1` はスーパーリアクション。`answer_id`：投票の選択肢。`event_id`：Discord のイベント
- 本文は入っていない。中身は `/v1/messages?ids=…` でまとめて取る（下の10）
- `at` は Neplector が知った時刻。発言の時刻は `messages.created_at`。止まっていた分は、この2つが大きく離れる
- 消された発言は「消えた」の行だけが残る。外れた人の行は消える。誰のものかが消えたリアクションは、`user_id` が空の `reaction.remove` になる
- **30日より古い行は消える**。`after` が `first_seq` より前の番号から2つ以上離れていたら、読めなかった分がある
- 取り込みで過去の発言が足されたときも `message.create` が来る。作る前の発言を流したくないサービスは、`messages.created_at` で見分ける

## 8. 本文（ADR 0028 判断1）

```
/v1/texts?ids=123,456
→ {"texts": [{"message_id": "123", "content": "…", "edited_at": null}]}
```

- 一度に100個まで。無い発言は答えに入らない
- **設定の日（`[api]` の `bodies_from`。例 `bodies_from = 2026-12-01`。`"` で囲まない）より前は 403**。設定が無ければ、ずっと閉じている。告知を投稿した日を書いて開ける（ADR 0037）
- 外れた人の発言・消された発言・1年たった本文は取れない
- サービスは本文を貯めない（ADR 0026 判断3）。残せるのは、自分で作ったまとめと ID（ADR 0034 判断6）

## 9. 見張り（ADR 0041）

**取りすぎても止めない**。運営者に知らせるだけ（発案者）。1人の量を数える（キーごとではなく人ごと）。

| 設定（`[api]`） | 既定 | 超えたら知らせる量 |
|---|---|---|
| `hourly_text_alert` | 5,000 | 1時間に取った本文の件数 |
| `hourly_row_alert` | 100,000 | 1時間に取った表・変更・忘れるものの行 |
| `daily_text_alert` | 30,000 | 1日（コミュニティの時刻）に取った本文の件数 |
| `daily_row_alert` | 500,000 | 1日に取った行 |

- それぞれの目安をまたいだときに1回だけ知らせる（2026-11-09 に本文は約1.7万件なので、全部を1回取ると知らせが来る）
- 新しい場所（IP アドレスのまとまり）からつながったときも、人と場所の組ごとに1回知らせる。記録に残すのもまとまりだけ
- 知らせは、Neplector の本体が1分以内に運営者へ DM で送る
- 止める・確かめる・戻す（運営者だけ）：`neplector key stop --user <人の ID>`・`neplector key stopped`・`neplector key unstop --user <人の ID>`
- まだ無いもの：見張りの画面

## 10. 発言をまとめて取る（ADR 0039）

変わったことを受けたあと、表ごとに問い合わせなくても、1回で全部取れる。

```
/v1/messages?ids=123,456
→ {"bodies_open": true,
   "messages": [{"message_id": "123", "thread_id": "…", "author_id": "…", "created_at": "…", "reply_to_id": null, "flags": 4096, "webhook_id": null, "…": "…",
                 "content": "本文",
                 "attachments": [{"attachment_id": "…", "kind": "image", "size": 1234, "url": "…", "url_at": "…", "width": 640, "height": 480, "duration_secs": null, "spoiler": 1, "…": "…"}],
                 "links": [{"url": "…", "domain": "…"}], "mentions": [{"kind": "user", "target_id": "…"}], "stickers": [],
                 "reactions": [{"emoji": "名前:ID", "user_id": "…", "burst": 0}],
                 "reply": {"kind": "reply", "parent_id": "…", "source": "ai", "decided_at": "…"},
                 "forward": null,   // 転送なら {"source_message_id": "…", "source_channel_id": "…", "source_guild_id": "…", "source_created_at": "…", "content": "中身の文"}
                 "poll": {"question": "…", "expires_at": "…", "multiselect": 0, "answers": [{"answer_id": 1, "text": "…", "emoji": null}], "votes": [{"answer_id": 1, "user_id": "…"}]}}]}
```

- 一度に100個まで。無い発言（外れた人・消された発言）は答えに入らない
- `content` は本文。**開く日より前と、本文の無い発言（bot の投稿など）は `null`**。添付の名前（`attachments[].filename`・`title`。ADR 0045）も同じ。転送の中身の文（`forward.content`）も同じ。転送の添付は `from_forward` が `1`（ADR 0040）。元の発言者は Discord が渡さないので分からない
- 数え方：発言の数を行に、本文を返した数を本文に数える（9）
- `flags` の主なもの：`4`（リンクの展開を隠す）・`4096`（サイレント）・`8192`（ボイスメッセージ）。`spoiler` が `1` の添付は、そのまま見せない
- `url` の期限は [ADR 0036 判断7](../decisions/0036-instant-recording-and-change-log.md)。カスタム絵文字の `名前:ID` は、`/v1/tables/emojis` で引く
- 変わったことの `message_id` を集めて渡すとよい
