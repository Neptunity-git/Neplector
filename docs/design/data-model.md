# 設計：データの形

> 2026-10-29 発案者と確認済み（[ADR 0012](../decisions/0012-shared-data-shape.md)。足した事実は [ADR 0014](../decisions/0014-more-facts.md)。「未実装」と書いた表はまだ `db.py` に無い）。全体の作りは [overview.md](overview.md)。
> 表の形を変えたら、`meta` の `schema_version` を上げ、[schema-changes.md](schema-changes.md) に書く。表を作る SQL は `work/neplector/db.py`。
> ID（Discord の ID）は文字列のまま持つ。日時は UTC の ISO 8601 文字列（例 `2026-10-28T01:00:00+00:00`）。

## 層の考え方

| 層 | 中身 | 置き場所 | サービスから |
|---|---|---|---|
| 原本 | 会話の本文 | `shared.db` の `texts` | API の `/v1/texts` で、設定の日から（ADR 0028） |
| 台帳 | いつ・誰が・どこで・誰に返信・リアクション・リンク・添付の種類・メンション（本文なし）、スレッドの題名、ボイスチャンネルの出入り、Discord のイベント | `shared.db` | 読める |
| 名簿 | メンバーの名前・アイコン・参加日・ロール | `shared.db` | 読める |
| 読み取り | AI が読んだ結果（発言ごとの印、会話のまとまりごとの空気・話題・出来事） | `shared.db` | 読める |
| 集計 | 日ごと・人ごとの数 | `shared.db` | 読める |
| 内部 | 取り込みの進み具合、除外の一覧、名前の整理の記録 | `private.db` | 見えない |

**除外した人・削除されたアカウントは、`shared.db` のどの表にも出てこない。**

## private.db（Neplector だけが開く）

| 表 | 列 | 説明 |
|---|---|---|
| `cursors` | channel_id（主キー）, last_message_id, updated_at | どこまで取り込んだか |
| `excluded` | user_id（主キー）, source（`command` / `config` / `deleted_account`）, since | 除外の一覧 |
| `forget_queue` | seq（主キー）, kind（`user` / `message` / `thread`）, target_id, queued_at | サービスに「忘れて」と伝える待ち行列（ADR 0022）。忘れるコマンドのある全部のサービスに伝わったら消す。サービスごとの伝え済みの位置は `state` の `forget.サービスの名前` |
| `topic_checked` | name（主キー） | 前回の名前の整理で見た名前（新しい名前があるかの判断に使う） |
| `pending_reactions` | message_id, emoji, user_id, reacted_at | まだ台帳に無い発言へのリアクション。台帳に入ったら `reaction_times` に移す。2日たっても入らなければ捨てる |
| `auto_channels` | channel_id（主キー）, guild_id, kind, since, fetched_whole | カテゴリの中で、自動で読んでいるチャンネル（ADR 0040）。`fetched_whole`：過去の発言まで取り終わった |
| `read_cursors` | thread_id（主キー）, read_until | スレッドごとに、どこまで読んだか（最後に読んだ発言の時刻。ADR 0015 判断2）。同じ会話の組は、組の ID（`pair_id`）で1つ（ADR 0048） |
| `state` | key（主キー）, value | 最後に読んだ区切り、最後に本文を消した日など |
| `recently_deleted` | item_id（主キー）, deleted_at | Discord で消された発言とスレッドの ID を2日覚える。取り込みの途中で消されたものを、古い答えで書き戻さないため（ADR 0036）。外れた人の分は入れない |
| `image_queue` | message_id, attachment_id（2つで主キー）, created_at, queued_at, status（`waiting` / `done` / `gave_up`）, attempts, last_error, updated_at | 画像を読む順番待ち（ADR 0063 判断4）。画像1枚に1行。読み終えても行を残し「もう積んだ」の目印にする。`created_at`：画像を貼った発言の日時（古い順に読む）。`attempts`：送り直しを数える失敗の回数（5回で諦める） |

## shared.db（サービスは読み取り専用）

### 決まりごと

| 表 | 列 | 説明 |
|---|---|---|
| `meta` | key（主キー）, value | `schema_version`、`platform`（`discord`）、`community_id`（サーバーの ID）、`timezone`、`update_hours`、`read_through`（この時刻より前の会話は、全部読み終わった。ADR 0015。サービスは自分の時刻に動くとき、これを見る） |
| `runs` | run_id, started_at, finished_at, status, conversations_read, ai_calls, cost_usd | 処理の記録。`conversations_read`：その回に読んだ会話の数 |

### 台帳

| 表 | 列 | 説明 |
|---|---|---|
| `servers` | guild_id（主キー）, name, icon_url | サーバーの名前とアイコン（ADR 0039。30分ごと） |
| `channels` | channel_id（主キー）, kind（`text` / `forum`）, name, guild_id, category_id, reading | 読んでいるチャンネル（チャンネル名は運営者が付けたものなので入れる）。`guild_id`：サーバー（ADR 0035 判断4）。`category_id`：Discord のカテゴリ。`reading`：今も読んでいるか（0 は読むのをやめた。記録は残る。ADR 0040）。ボイスチャンネルは入らない |
| `categories` | category_id（主キー）, guild_id, name, position | 読んでいるチャンネルが入っているカテゴリ（ADR 0039）。読むチャンネルの無いカテゴリは載せない |
| `conversation_pairs` | item_id（主キー）, pair_id, kind（`channel` / `thread`）, paired_at | 同じ会話の組（ADR 0035 判断7・0048）。別のサーバーの同じ名前のチャンネルと、その中の同じ題名のスレッド。`pair_id` は組の中でいちばん小さい ID。名前を見るのは組を作るときだけ |
| `forum_tags` | channel_id, tag_id, name, emoji | フォーラムで選べるタグ（ADR 0039）。`emoji`：普通の絵文字、またはカスタム絵文字の `:ID` |
| `emojis` | emoji_id（主キー）, guild_id, name, animated, available | サーバーのカスタム絵文字（ADR 0039。30分ごと）。消された絵文字の行は無くなる。画像は `https://cdn.discordapp.com/emojis/<ID>.png`（アニメは `.gif`） |
| `threads` | thread_id（主キー）, channel_id, owner_id, created_at, title, tags, guild_id, archived, locked | スレッド。題名とフォーラムのタグ（運営者が用意した選択肢）を入れる。立てた人（`owner_id`）が外れたら、`owner_id` と `title` を空にする（[ADR 0012](../decisions/0012-shared-data-shape.md) 判断1）。**招かれた人だけのスレッドは入らない**（ADR 0039） |
| `texts` | message_id（主キー）, thread_id, created_at, content, edited_at | 発言の本文。1年たったら行ごと消す（`thread_id`・`created_at` は、消す行を探すため）。API の表の窓口には出さず、`/v1/texts` だけが、台帳にある発言の分を設定の日から返す（ADR 0028 判断1） |
| `messages` | message_id（主キー）, thread_id, channel_id, author_id, created_at, reply_to_id, counted, has_attachments, length, type, edited_at, pinned, sticker, forwarded, guild_id, flags, webhook_id | 発言。`counted`：人の普通の発言で、本文・添付・スタンプ・転送・投票のどれかがある（数えてよい発言。ADR 0019 判断2・0039。AI が読むのは本文のあるもの＝`length > 0` だけ）。`flags`：Discord の印の番号（4 リンクの展開を隠す・4096 サイレント・8192 ボイスメッセージなど）。`webhook_id`：Webhook の投稿なら、その ID。`length`：本文の文字数（本文を消したあとも残る）。`type`：Discord の発言の種類の番号（0 普通・19 返信など）。`edited_at`：最後に編集された日時（中身の前後は残さない）。`pinned`：ピン留めされているか。`sticker`：スタンプがあるか。`forwarded`：転送か（転送は返信ではないので `reply_to_id` は空） |
| `reactions` | message_id, emoji, user_id, burst | リアクション。付けた人ごとに1行。`emoji`：普通の絵文字、またはカスタム絵文字の `名前:ID`。`burst`：スーパーリアクションなら 1（同じ人が同じ絵文字で両方付けても1行） |
| `reaction_times` | message_id, emoji, user_id, reacted_at | リアクションを付けた時刻（bot が知らせを受けた時刻）。2026-11-02 から。それより前と、bot が止まっていたあいだの分は無い（ADR 0019） |
| `links` | message_id, url, domain | 本文に書かれた URL（そのまま）と、そのドメイン（小文字。先頭の `www.` を取る。例 `github.com`）。同じ発言の同じ URL は1行（ADR 0014） |
| `attachments` | message_id, kind, count | 添付の種類（`image` / `video` / `audio` / `other`）ごとの数 |
| `attachment_files` | message_id, attachment_id, kind, content_type, extension, size, url, url_at, width, height, duration_secs, spoiler | 添付の1つずつ（ADR 0036・0039）。`size`：バイト数。`url`：Discord の URL（期限があり、取り込みのたびに新しくなる。`url_at` が取った時刻）。`spoiler`：隠された添付なら 1。`from_forward`：転送の中身の添付なら 1。ファイル自体とファイル名は残さない（拡張子だけ） |
| `attachment_names` | message_id, attachment_id, filename, created_at, title | 添付のファイル名と元の名前（ADR 0045。日本語などは `title` にだけ残る）。本文と同じ扱い：API の表の窓口に出さず、`/v1/messages` だけが設定の日から返す。1年で消す。人の発言の分だけ。`attachment_files.url` の最後にも名前が入っているが、ASCII 以外の文字は Discord が落としている |
| `message_stickers` | message_id, sticker_id, name, format_type | 発言に付いたスタンプ（ADR 0039） |
| `forwards` | message_id（主キー）, source_message_id, source_channel_id, source_guild_id, source_created_at | 転送の元の場所と時刻（ADR 0039） |
| `forward_texts` | message_id（主キー）, thread_id, created_at, content | 転送の中身の文（ADR 0040）。本文と同じ扱い：API の表の窓口に出さず、`/v1/messages` だけが設定の日から返す。1年で消す。AI には渡さない |
| `mentions` | message_id, kind, target_id | 呼んだ相手。kind：`user`（target_id は人）/ `role`（ロール）/ `everyone`（`@everyone`・`@here`。target_id は空）。外れた人を呼んだ行は入れない |
| `polls` | message_id（主キー）, question, expires_at, multiselect | Discord の投票。問いの文は、スレッドの題名と同じ扱いで渡す（ADR 0019 判断3） |
| `poll_answers` | message_id, answer_id, text, emoji | 投票の選択肢と、その文と絵文字 |
| `poll_votes` | message_id, answer_id, user_id | 誰がどの選択肢に入れたか（入れたときに知らせで記録し、取り込みで合わせる。開いている投票は、発言が古くても聞き直す。ADR 0039。外れた人の票は入れない）。Discord が数えた数は持たないので、数えるときはこの行を数える |
| `listening_periods` | started_at, ended_at | bot が Discord の知らせを受けていた期間（ADR 0020）。この外の時間のボイス・リアクションの時刻・削除は、記録できていない（「無かった」ではなく「分からない」）。受けているあいだは `ended_at` が1分ごとに進む |
| `voice_channels` | channel_id（主キー）, guild_id, name, category_id | 出入りを記録するボイスチャンネルの名前（ADR 0040。30分ごと） |
| `voice_sessions` | user_id, channel_id, started_at, ended_at, cut | ボイスチャンネルに居たあいだ。居る途中は `ended_at` が空。bot が止まっていて終わりが分からないときは、最後に確かめた時刻を入れて `cut = 1` |
| `reply_links` | message_id（主キー）, kind, parent_id, source, decided_at, model, prompt_version | 発言の応答先（ADR 0030）。kind：`new`（前を受けていない）・`continuation`（連投）・`reply`（前の発言を受けた）・`unknown`（AI が読めなかった）。parent_id：受けた発言。`reply` で空なら「前の発言を受けたが、どれかは分からない」か、親が消された。source：`button`（返信ボタン。事実）・`ai`。動かし始めた後の発言だけで、本文の無い発言には行が無い |
| `changes` | seq（主キー）, at, kind, message_id, thread_id, channel_id, user_id, emoji, counted, burst, answer_id, event_id | 変わったことを起きた順に番号付きで残す記録（ADR 0036）。列は seq, at, kind, message_id, thread_id, channel_id, user_id, emoji, counted, burst, answer_id, event_id。kind の全部は [api.md](api.md) の7。`at`：Neplector が知った時刻（発言の時刻は `messages.created_at`）。`user_id`：発言した人・リアクションの人・スレッドを立てた人。`counted`：発言の行だけ。本文は入れない。30日で消える。消された発言は「消えた」の行だけが残り、外れた人の行は消える |

- bot の発言とシステムのメッセージも台帳には入れ、`counted = 0` にする（返信先として必要なことがあるため。ADR 0012 判断3）
- 消された発言は、行ごと消す（その発言へのリアクション・印・まとまりの所属も）

### 名簿

| 表 | 列 | 説明 |
|---|---|---|
| `members` | user_id（主キー）, display_name, avatar_url, is_bot, joined_at, first_message_at | サーバーのメンバー（bot も `is_bot = 1` で載せる。抜けた人も残す）。`joined_at`：サーバーに入った日。`first_message_at`：読んでいるチャンネルで初めて話した日時 |
| `member_servers` | guild_id, user_id（2つで主キー）, display_name, avatar_url, joined_at | サーバーごとの今の名前・アイコン・参加日（ADR 0035 判断4）。抜けた人の行は消える。`members` は1人1行で、最初のサーバーの分を優先する |
| `membership_snapshots` | recorded_at, user_id, guild_id | その時点のサーバーのメンバー（サーバーごとに、変わったときだけ記録。統計の分母。出入りはこの差で分かる） |
| `roles` | role_id（主キー）, name, position, active, guild_id | サーバーのロール（今の名前と並び順。`@everyone` のロールは入れない）。消えたロールは名前を残して `active = 0`（過去の記録の名前が分かるように） |
| `role_snapshots` | recorded_at, user_id, role_id | その時点で、誰がどのロールか（サーバーごとに、変わったときだけ記録。どのサーバーかはロールで分かる）。「いつからいつまで、どのロールだったか」が分かる |

使いやすくするためのビュー（記録は2026-10-30から。それより前は分からない）：

| ビュー | 列 | 中身 |
|---|---|---|
| `role_periods` | user_id, role_id, started_at, ended_at | 誰が・どのロールに・いつから・いつまで。`ended_at` は、そのロールが無くなった最初の記録の時刻（今も続いていれば空） |
| `membership_periods` | user_id, started_at, ended_at, guild_id | 誰が・どのサーバーに・いつから・いつまでメンバーだったか |

例：ロールごとの発言数 ＝ `messages` を `role_periods` と、`author_id = user_id` かつ `started_at <= created_at`、かつ（`ended_at` が空か `created_at < ended_at`）でつなぐ。記録はおよそ1時間ごとなので、変わった時刻は最大1時間ずれる

### Discord のイベント（ADR 0014。`events.py`。今は `members` のコマンドで、メンバーと一緒に取る）

AI が読む「出来事」（`event_mentions`）と区別するため、表の名前は `scheduled_events` にする。

| 表 | 列 | 説明 |
|---|---|---|
| `scheduled_events` | event_id（主キー）, channel_id, location, creator_id, name, start_at, end_at, status, interested, guild_id | 題名・日時・場所（ボイスチャンネル、または書かれた場所）・状態（`scheduled` / `active` / `completed` / `canceled`）・「興味あり」の人数。説明文は入れない。作った人が外れたら `creator_id` と `name` を空にする |
| `event_interests` | event_id, user_id | 「興味あり」を押した人 |

### 読み取り

| 表 | 列 | 説明 |
|---|---|---|
| `readings` | reading_id（主キー）, window_start, window_end, model, prompt_version, read_at | 会話1つの読み取りごと（版2から）。`window_start`・`window_end`：その会話の最初と最後の発言の時刻（版1では12時間の区切り） |
| `labels` | reading_id, message_id, label, target_user_id, target_message_id, reason | 発言ごとの印。`label` は下の語彙。対象が無い印は対象の列が空 |
| `segments` | segment_id（主キー）, reading_id, mood | 会話のまとまり（AI に1回で渡した範囲のうち、区切りの中の発言） |
| `segment_messages` | segment_id, message_id | まとまりに入っている発言 |
| `topic_mentions` | segment_id, raw_name, message_id | 話題と、その根拠の発言（AI が付けた名前のまま） |
| `event_mentions` | segment_id, kind, message_id | 出来事と、その根拠の発言 |
| `topic_names` | raw_name（主キー）, name | 話題の名前の表。AI が付けた名前 → まとめた名前（別名の表と「日常の雑談」の決まりを当てたあと） |
| `image_readings` | image_reading_id（主キー）, message_id, attachment_id, kind（`photo` / `screenshot` / `illustration` / `document` / `other`）, spoiler, text_model, describe_model, prompt_version, read_at | 画像を読んだ1回ごと（ADR 0063 判断5。版3から）。種類は印と同じ扱い（1年を過ぎても残る）。読み直すと行が増える。`spoiler`：ネタバレの画像 |
| `image_texts` | image_reading_id（主キー）, message_id, attachment_id, created_at, text, description | 画像に写っている文字と、何が写っているかの説明（ADR 0063 判断5。版3から）。本文と同じ扱い：API の表の窓口に出さない。1年で消す。`created_at`：画像を貼った発言の日時 |

**印の語彙**（[ADR 0016](../decisions/0016-generic-labels-and-reaction-meanings.md)。「何が起きたか」だけ）：
`question`・`answer`（相手：質問の発言）・`request`（相手：人）・`gratitude`・`celebration`・`welcome`（相手：人、必須）・`agree`・`disagree`（相手：発言、必須）・
`proposal`・`wish`・`opinion`・`humor`・`share`・`work`・`progress`・`learned`・`personal_news`・`self_intro`・`announcement`・`decision`。定義は ADR 0016。

- 理由の文（`reason`）には、心や体の状態・悩み・人間関係の気持ちの中身を書かない（ADR 0016 判断2）
- 空気（`mood`）と出来事（`event_mentions`）は、版1の読み取りにだけある。版2からは読まない（ADR 0016 判断4。表は、版1の分を読み直すまで残す）

**リアクションの意味**（ADR 0016 判断3。未実装）：

| 表 | 列 | 説明 |
|---|---|---|
| `reaction_meanings` | message_id, user_id, meaning, strong | 1人が1つの発言に付けたリアクションの組に、運営者の決まり（絵文字 → 意味・組み合わせ・強める絵文字）を当てた結果。意味ごとに1行。`strong`：強め（1/0）。`reactions` と決まりから作り直せる |

意味の語（25）：`laugh`・`agree`・`same`・`interest`・`praise`・`like`・`excited`・`surprise`・`sympathy`・`envy`・`thinking`・`confused`・`thanks`・`celebrate`・
`cheer`・`appreciate`・`ack`・`no`・`tsukkomi`・`react`・`join`・`join_watch`・`decline`・`volunteer`・`want`

**同じ発言を何度読んだときは**：区切りの読み直しや、指示の版を上げての読み直しで、同じ発言に複数の読み取りが付く。
サービスは、ふつうは「その発言を最後に読んだ読み取り」（その発言が入ったまとまりのうち、`reading_id` がいちばん大きいもの）だけを使う。そのためのビューを用意する：

| ビュー | 中身 |
|---|---|
| `current_labels` | 発言ごとに、最後に読んだ読み取りの印だけ |
| `current_segments` | 発言ごとに、最後に読んだまとまりだけ（Neptalyst の「最後に読んだ場面を使う」決まり） |
| `current_topics` | `current_segments` の話題の根拠を、まとめた名前で（`topic_names` を当てたもの） |
| `current_events` | `current_segments` の出来事の根拠 |

### 集計

| 表 | 列 | 説明 |
|---|---|---|
| `daily_stats` | day, user_id, messages, replies_sent, replies_received, reactions_given, reactions_received | コミュニティのタイムゾーンの1日ごと・人ごと。処理のたびに、変わった日だけ作り直す |
| `daily_labels` | day, user_id, label, count | 1日ごと・人ごと・印ごとの数（最後に読んだ読み取りの印だけ。数が 0 の行は無い） |

`daily_stats`・`daily_labels` は台帳と読み取りから作り直せる（消えても困らない）。サービスがよく使う数を、毎回数えなくて済むようにするための表。

## data/api（本体が書き、API が読むファイル。ADR 0031）

| ファイル | 中身 | 説明 |
|---|---|---|
| `keys.json` | prefix, sha256, user_id, label, created_at | API のキー。キーそのものは残さない（ハッシュと先頭7文字だけ。ADR 0028）。`neplector key` が書く |
| `forget.db` の `forget_log` | seq（主キー）, kind, target_id, queued_at | 忘れるもの。`serve` が `forget_queue` から1分ごとに写す。**30日より古いものは消す**。外れた人の ID が入るので `shared.db` には入れない |

問い合わせの記録は `data/logs/api-access.jsonl`（API が書く。キーそのものは残さない）。
見張りは `data/api/alerts.jsonl`（運営者への知らせ）・`places.json`（人ごとの、つないだ場所のまとまり）・`stopped.json`（運営者が止めた人）。ADR 0041。

## 除外・削除・期限のときに消すもの

| きっかけ | private.db | shared.db |
|---|---|---|
| 本人が外れた・運営者が外した・削除されたアカウント | ほかの人の `texts` の、その人を呼んだところを `@unknown-user` に変える（ADR 0039） | その人の `messages`（と、その発言の `links`・`attachments`・`mentions`・投票）・`reactions`・`reaction_times`・`poll_votes`・`labels`（その人の発言のもの）・`members`・`membership_snapshots`・`role_snapshots`・`voice_sessions`・`event_interests`・`daily_stats`。ほかの人の印でその人を対象にしたものは、対象の列を空にする。ほかの人の発言でその人を呼んだ `mentions` の行は消す。その人が立てたスレッドは、`owner_id` と `title` を空にする。その人が作ったイベントは、`creator_id` と `name` を空にする |
| Discord でスレッドが消された | そのスレッドの発言の `texts` | その `threads`・`conversation_pairs` の行と、その中の発言について上の行と同じもの |
| Discord でチャンネルが消された | そのチャンネルの発言の `texts` | その `channels`・`forum_tags`・`conversation_pairs` の行。中のスレッドごとに下の行と同じもの（ADR 0039） |
| Discord で発言が消された | その発言の `texts` | その発言の `messages`・`reactions`・`reaction_times`・`links`・`attachments`・`attachment_files`・`message_stickers`・`forwards`・`mentions`・`polls`・`poll_answers`・`poll_votes`・`labels`・`segment_messages`・`topic_mentions`・`event_mentions` |
| 1年たった | その発言の `texts` | 何も消さない（題名も消さない。ADR 0012 判断1） |

外れた人の発言は、「誰のものでもない発言」として数だけ残すこともしない（[ADR 0011](../decisions/0011-optout-details.md) 判断1）。
