# discord.py への置き換え：項目の棚卸し（ADR 0046 の0）

- 日付: 2026-11-10
- 確かめた版: discord.py 2.7.1（PyPI の配布物の中身を読んで確かめた。記憶ではない）
- 目的: アプリが読む Discord の項目が、discord.py の**公開の**部品のどこにあるかを決める。変換係（`discord_shapes.py`）の仕様のもと
- **これは移行のときの記録**。今の Discord との境目（ファイルの役目・足すときに触る所）は [serve.md](serve.md) の2「Discord との境目」。ファイルの名前は、その後 `discord_client.py` → `discord_requests.py` に変えた

## 0. まとめ

- **アプリが読む項目は、すべて公開の部品から取れる**。内部向けの部品（`HTTPClient`・`_applied_tags` など、名前が `_` で始まるもの）は要らない
- ただし公開の部品のいくつかは、**discord.py がゲートウェイから受けて覚えている「サーバーの様子」**（ロール・チャンネル・スレッドの一覧）を使って項目を埋める。覚えていないと、黙って空になる（スレッドのタグ・ロールへのメンション・メンバーのロール）。そのため **Discord への頼みごとは、ゲートウェイにつないでサーバーの様子を受け取った discord.py からだけ行う**（4の1）
- 知らせは、すべて公開のイベントに対応がある。1つだけ、イベントの「興味あり」の増減は、discord.py がその人を覚えていないと捨てられるので、30分ごとの記録で直す（4の2）
- 頼みごとの関数（`discord_client.py`）31個のうち、**8個はどこからも使われていない**。移さずに消す（4の4）

## 1. 頼みごと（`discord_client.py` の関数）

| 今の関数 | 使っているところ | discord.py の公開の呼び方 |
|---|---|---|
| `get_channel` | collector・fetch | `client.get_channel(id)`（覚えているもの）／`await client.fetch_channel(id)` |
| `get_forum_tags` | collector | フォーラムの `available_tags` |
| `list_active_threads` | collector | `await guild.active_threads()` |
| `list_archived_threads` | collector | `channel.archived_threads(limit=None)`（めくりは discord.py がやる） |
| `iter_messages` | collector・backup | `channel.history(limit=None)`（新しい順。今と同じ） |
| `iter_reactors` | collector | `reaction.users()`／スーパーリアクションは `reaction.users(type=ReactionType.burst)` |
| `iter_poll_voters` | collector・polls | `message.poll.get_answer(id).voters()`。polls.py は発言を持っていないので、先に `await channel.fetch_message(id)`（1回増える） |
| `post_message` | activity_log・cli | `await channel.send(content, file=…, silent=True, allowed_mentions=AllowedMentions.none())` |
| `post_file` | backup | 同じ（`discord.File`） |
| `delete_message` | backup | `await channel.get_partial_message(id).delete()` |
| `get_own_user_id` | backup | `client.user.id` |
| `open_dm` | cli | `await (await client.fetch_user(id)).create_dm()` |
| `get_application_id`・`upsert_guild_command` | bot | `CommandTree` に `/neplector` を置き、`await tree.sync(guild=…)`。**まるごと入れ替え**になる（4の3） |
| `respond_to_interaction`・`edit_original` | command_desk | `interaction.response.defer()`・`send_modal()`、`await interaction.edit_original_response(…)` |
| `list_guild_members` | cli（名簿） | `guild.fetch_members(limit=None)`。intents に Server Members が要る（ADR 0046 判断5） |
| `list_guild_channels` | category_reading・server_facts | discord.py が覚えている `guild.channels`。`fetch_channels()` は、discord.py の知らない種類（2026-11 に種類 20）が1つあると一覧ごと失敗する |
| `list_emojis` | server_facts | `await guild.fetch_emojis()` |
| `list_roles` | category_reading・cli・fetch | `await guild.fetch_roles()` |
| `list_scheduled_events` | cli | `await guild.fetch_scheduled_events()` |
| `list_event_users` | cli | `event.users()` |
| `get_guild` | server_facts | `await client.fetch_guild(id)` |
| 失敗（`DiscordError` の `status`・`body["code"]`） | fetch・category_reading ほか | `discord.HTTPException` の `status`・`code`。窓口で `DiscordError` に包み直し、呼ぶ側は変えない |

**使われていない8個**（移さずに消す）：`get_user`・`add_reaction`・`get_guild_owner`・`start_thread`・`get_or_create_webhook`・`execute_webhook`・`bot_joined_at`・`send_followup`

## 2. 知らせ（`gateway_events.py`・`serve.py` が受ける種類）

| 今の種類 | discord.py のイベント | 注意 |
|---|---|---|
| `GUILD_CREATE` | `on_guild_available`・`on_guild_join`（`Guild`） | ボイスに居る人は `channel.voice_states`（人の ID → 状態。メンバーを覚えていなくても取れる）。イベントは `guild.scheduled_events`、スレッドは `guild.threads` |
| つないだ・再開した・切れた | `on_ready`・`on_resumed`・`on_disconnect` | ADR 0046 判断4 |
| `MESSAGE_CREATE` | `on_message`（`Message`） | 書いた人は、知らせの中身から `Member` が作られる（覚えていなくてよい） |
| `MESSAGE_UPDATE` | `on_raw_message_edit` の `.message` を変換係に通す | discord.py 2.7.1 は、編集の知らせのたびに中身の揃った `Message` を作る（欠けていれば discord.py の中で失敗する）。今の「中身が欠けた知らせは無視する」決まりには、もう当たらない |
| `MESSAGE_DELETE`・`_BULK` | `on_raw_message_delete`・`on_raw_bulk_message_delete` | ID だけ |
| `THREAD_CREATE`・`THREAD_LIST_SYNC` | `on_thread_join`（`Thread`） | discord.py は「まだ覚えていないスレッド」だけを知らせる。今の `thread_seen` も「無いときだけ足す」ので、結果は同じ |
| `THREAD_UPDATE` | `on_raw_thread_update`（届いたままの `.data`）。覚えていないスレッドは、加えて `on_thread_join` | |
| `THREAD_DELETE` | `on_raw_thread_delete` | |
| `CHANNEL_CREATE`・`UPDATE`・`DELETE` | `on_guild_channel_create`・`update`・`delete` | |
| `MESSAGE_POLL_VOTE_ADD`・`REMOVE` | `on_raw_poll_vote_add`・`remove` | |
| `VOICE_STATE_UPDATE` | `on_voice_state_update`（`Member`, 前, 後） | 知らせの中のメンバーから `Member` が作られるので、メンバーを覚えていなくても捨てられない |
| `MESSAGE_REACTION_ADD`・`REMOVE`・`REMOVE_EMOJI`・`REMOVE_ALL` | `on_raw_reaction_add`・`remove`・`clear_emoji`・`clear` | `.burst`・`.member`（bot か）・`.emoji` がある |
| `GUILD_SCHEDULED_EVENT_CREATE`・`UPDATE`・`DELETE` | `on_scheduled_event_create`・`update`・`delete` | |
| `GUILD_SCHEDULED_EVENT_USER_ADD`・`REMOVE` | （受けない） | その人を覚えていないと discord.py が捨てるので、30分ごとの記録で直す（4の2） |
| `INTERACTION_CREATE` | `CommandTree` のコマンド、ボタン・入力欄は `on_interaction` | 届いたままの中身は `interaction.data`（公開） |

## 3. 項目の対応（変換係が作る形）

「覚えている様子が要る」に ● がある項目は、ゲートウェイにつないだ discord.py からでないと空になる。

### 発言（`models.parse_message`・`backup`・`live_messages._member_seen`）

| 今の項目 | discord.py | 要る |
|---|---|---|
| `id`・`timestamp`・`edited_timestamp` | `id`・`created_at`・`edited_at` | |
| `author.id`・`bot`・`global_name`・`username` | `author.id`・`bot`・`global_name`・`name` | |
| `member.nick`・`avatar`・`joined_at`（名簿を直す） | `author`（`Member`）の `nick`・`guild_avatar.key`・`joined_at` | |
| `author.avatar` | `author.avatar.key` | |
| `webhook_id`・`type`・`content`・`pinned`・`flags` | `webhook_id`・`type.value`・`content`・`pinned`・`flags.value` | |
| `message_reference.type`・`message_id`・`channel_id`・`guild_id` | `reference.type.value`・`message_id`・`channel_id`・`guild_id` | |
| `message_snapshots[0].message` の `content`・`timestamp`・`attachments`・`sticker_items` | `message_snapshots[0]` の `content`・`created_at`・`attachments`・`stickers` | |
| `mentions[].id` | `mentions[].id` | |
| `mention_roles` | `role_mentions[].id` | ● |
| `mention_everyone` | `mention_everyone` | |
| `sticker_items[]` の `id`・`name`・`format_type` | `stickers[]` の `id`・`name`・`format.value` | |
| `reactions[]` の `emoji`・`count`・`count_details.burst` | `reactions[]` の `emoji`（文字か、`id`・`name` を持つ絵文字）・`count`・`burst_count` | |
| `attachments[]` の `id`・`content_type`・`filename`・`size`・`url`・`width`・`height`・`duration_secs`・`title`・`flags`（伏せ字） | `attachments[]` の `id`・`content_type`・`filename`・`size`・`url`・`width`・`height`・`duration`・`title`・`is_spoiler()` | |
| `poll` の `question.text`・`answers[]`（`answer_id`・`poll_media.text`・`emoji`）・`expiry`・`allow_multiselect` | `poll` の `question`・`answers[]`（`id`・`text`・`emoji`）・`expires_at`・`multiple` | |

### スレッド・チャンネル（`models.parse_thread`・`collector`・`live_messages`・`category_reading`・`fetch`）

| 今の項目 | discord.py | 要る |
|---|---|---|
| スレッドの `id`・`parent_id`・`name`・`owner_id`・`type`（招かれた人だけのもの） | `id`・`parent_id`・`name`・`owner_id`・`type.value` | |
| `thread_metadata` の `create_timestamp`・`archived`・`locked` | `created_at`（2022年より前のスレッドは `None`。今と同じく ID から出す）・`archived`・`locked` | |
| `applied_tags` | `applied_tags[].id` | ● |
| `last_message_id` | `last_message_id` | |
| チャンネルの `id`・`type`・`name`・`position`・`parent_id` | `id`・`type.value`・`name`・`position`・`category_id` | |
| `permission_overwrites[]` の `id`・`allow`・`deny` | `overwrites` の鍵の `id`、値の `pair()` の `value` | |
| `available_tags[]` の `id`・`name`・`emoji_id`・`emoji_name` | `available_tags[]` の `id`・`name`・`emoji.id`・`emoji.name` | |

### サーバー・メンバー・ロール・絵文字・イベント（`members`・`server_facts`・`events`・`category_reading`）

| 今の項目 | discord.py | 要る |
|---|---|---|
| サーバーの `name`・`icon` | `name`・`icon.key` | |
| メンバーの `user.id`・`username`・`global_name`・`avatar`・`bot`、`nick`・`avatar`・`joined_at` | `id`・`name`・`global_name`・`avatar.key`・`bot`、`nick`・`guild_avatar.key`・`joined_at` | |
| メンバーの `roles` | `roles[].id`（`@everyone` も入る。今のコードはサーバー ID のロールを数えないので、結果は同じ） | ● |
| ロールの `id`・`name`・`position`・`permissions` | `id`・`name`・`position`・`permissions.value` | |
| 絵文字の `id`・`name`・`animated`・`available` | 同じ名前 | |
| イベントの `id`・`creator_id`・`name`・`channel_id`・`entity_metadata.location`・`scheduled_start_time`・`scheduled_end_time`・`status`・`guild_id` | `id`・`creator_id`・`name`・`channel_id`・`location`・`start_time`・`end_time`・`status.value`・`guild_id` | |
| 「興味あり」の人・リアクションした人・投票した人の `id`・`bot` | `id`・`bot` | |

### コマンド（`commands`・`command_desk`・`key_desk`）

移行のときの棚卸し。今は辞書の形を通さず、discord.py の流儀で受けて返す（ADR 0047：`app_commands.Group`・`DynamicItem`・`Modal`・`LayoutView`）。

| 今の項目 | discord.py |
|---|---|
| `id`・`token`・`application_id`・`type`・`guild_id`・`member.user.id` | `interaction` の `id`・`token`・`application_id`・`type.value`・`guild_id`・`user.id` |
| `data`（`name`・`options`・`custom_id`・`values`・`components`） | `interaction.data`（届いたままの辞書。公開） |
| 返す画面（ボタン・選択肢・Label で包んだ入力欄） | `discord.ui` の `View`・`Button`・`Select`・`Modal`・`Label`（2.7.1 にある） |

## 4. 見つかった問題

### 4の1 頼みごとは、ゲートウェイにつないだ discord.py からだけ行う

スレッドのタグ・ロールへのメンション・メンバーのロールは、discord.py が覚えているサーバーの様子で埋まる。ログインだけ（ゲートウェイにつながない）の discord.py で取り込むと、**黙って空のまま記録される**。

- serve は、ゲートウェイの discord.py をそのまま使う
- serve の外のコマンド（`neplector cycle`・`members`・`backup`・`restore`）も、ゲートウェイにつなぎ、サーバーの様子を受け取ってから頼み、終わったら切る。ADR 0046 判断3 の「ログインだけ」を、これに直す
- serve と同時に動かすと、同じ bot で2つの接続になる。Discord は認めている（つなぐ回数の上限は1日1000回）。2つめの接続が受けた知らせは捨てる

### 4の2 「興味あり」の増減の知らせ（決めた：30分ごとに直す）

discord.py は `GUILD_SCHEDULED_EVENT_USER_ADD`・`REMOVE` を、その人を覚えていないと捨てる。ADR 0046 判断5 でメンバーを覚えない設定にするので、ほぼ全部が捨てられる。

発案者が案A（知らせでは更新せず、30分ごとのイベントの記録で直す）を選んだ。「興味あり」の数は最大30分遅れる。`gateway_events.py` の `GUILD_SCHEDULED_EVENT_USER_ADD`・`REMOVE` の処理は消す。理由と却下した案は ADR 0046 判断5。

### 4の3 コマンドの登録は「まるごと入れ替え」になる

discord.py の公開の登録方法は、そのサーバーのこの bot のコマンドを、まるごと入れ替える（`tree.sync`）。1つずつ登録する方法（ADR 0024 判断1）は、内部向けの部品にしかない。

ADR 0024 判断1 が1つずつにしたのは、同じ bot を Neptalyst と分け合っていたため。ADR 0026 判断2 で bot は Neplector だけのものになり、Neptalyst は止まった（handoff の「今の状態」）ので、まるごと入れ替えてよい。0024 判断1 は 0046 で置き換える。

### 4の4 使われていない頼みごと

1 の表の8個は、どこからも呼ばれていない（テスト `test_discord_timeouts.py` が `add_reaction` を使うだけ）。置き換えのときに、テストごと消す。

## 5. まだ試作で確かめること

- `on_raw_message_edit` の `.data` で、今の「中身が欠けた知らせ」を見分けられるか
- `discord.ui` で、今の `/neplector key` の画面（Label で包んだ入力欄・25個までの選択肢・押せないボタン）が同じに作れるか
- コマンドの最初の返事が、3秒以内に出せるか
