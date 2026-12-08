# shared.db の表の形の変更の記録

`shared.db` の `meta` の `schema_version` と、変えた中身を書く（[data-model.md](data-model.md)）。

**切り替え（最初のサービスが shared.db を読み始める）までは、版は 1 のまま形を変える**（読む人がいないため）。
古いファイルを開いたときに直す処理は、`db.py` の `open_shared` に置く。切り替えのあとは、形を変えるたびに版を上げ、ここに書く。

## 版 3

- 2026-12-05：`image_readings`（画像を読んだ1回ごと。種類・spoiler・モデル・指示の版）と `image_texts`（画像に写っている文字と説明。API の表の窓口には出さない）を足した（ADR 0063 判断5）。読み始めるのは告知の追記のあとなので、それまでは空

## 版 2

- 2026-11-14：`conversation_pairs`（同じ会話の組。item_id, pair_id, kind, paired_at）を足した（ADR 0035 判断7・0048）。同期サービスが API で読み始めたので、ここから版を上げる

## 版 1（切り替え前の変更）

- 2026-10-30：`roles`・`role_snapshots` を足した（ADR 0014）
- 2026-10-30：`daily_stats` の印ごとの列をやめ、`daily_labels`（day, user_id, label, count）に分けた（ADR 0016。印の種類が変わっても表の形を変えずに済む）。
  古いファイルの `daily_stats` は、開くときに消して作り直す（台帳から作り直せる）
- 2026-10-31：`runs` の `windows_read`（読んだ区切りの数）を `conversations_read`（読んだ会話の数）に名前を変えた（ADR 0015）。古いファイルは開くときに列の名前を変える。
  `meta` に `read_through` を足した。`readings` の `window_start`・`window_end` は、版2から「会話の最初と最後の発言の時刻」の意味になった
- 2026-11-02：`reaction_times`（リアクションを付けた時刻）を足した（ADR 0019）
- 2026-11-02：ビュー `role_periods`・`membership_periods` を足した
- 2026-11-02：`messages` に `type`・`edited_at`・`pinned`・`sticker`・`forwarded` を足し、`counted` を「本文・添付・スタンプ・転送のどれかがある」に広げた。`links`・`attachments`・`mentions`・`polls`・`poll_answers`・`poll_votes` を足した（ADR 0014・0019）。古いファイルは、開くときに `messages` に列を足す。前からある発言の新しい列は、取り込み直す（直近7日・過去の取り込み）までは空（0）
- 2026-11-02：`listening_periods`（bot が知らせを受けていた期間）を足した（ADR 0020）
- 2026-11-09：`changes`（変わったことを番号付きで残す記録）を足した（ADR 0036）。足す前の発言の分の行は無い
- 2026-11-09：`reply_links`（発言の応答先）を足した（ADR 0030）
- 2026-11-09：複数のサーバーのために（ADR 0035 判断4）：`channels`・`threads`・`messages`・`roles`・`scheduled_events` に `guild_id`、`channels` に `category_id` を足した。`member_servers` を足した。`membership_snapshots` に `guild_id` を足して主キーに入れ、ビュー `membership_periods` に `guild_id` を足した。`role_periods` はサーバーごとの記録で区間を数える形にした。古いファイルは開くときに直し、次の記録で印を埋める
- 2026-11-09：`texts`（本文）を `private.db` から移した（ADR 0028 判断1。古いファイルは開くときに移す。API の表の窓口には出さない）。`attachment_files`（添付の1つずつ）を足した（ADR 0036）
- 2026-11-09：サービスが使う事実を足した（ADR 0039）：`servers`・`categories`・`forum_tags`・`emojis`・`message_stickers`・`forwards` を足した。`messages` に `flags`・`webhook_id`、`threads` に `archived`・`locked`、`attachment_files` に `width`・`height`・`duration_secs`・`spoiler`、`reactions` に `burst`、`poll_answers` に `emoji`、`changes` に `burst`・`answer_id`・`event_id` を足した。`counted` は投票だけの発言も 1 にした。古いファイルは開くときに列を足し、前からの発言の新しい列は `neplector backfill --no-reread` で埋まる。`meta` の `schema_version` は、開くたびにコードの版を書くようにした（前は最初の1回だけで、版を上げても変わらなかった）
- 2026-11-09：カテゴリごとに読む・転送の中身（ADR 0040）：`forward_texts` を足した（API の表の窓口には出さない）。`channels` に `reading`、`attachment_files` に `from_forward`、`forwards` に `source_created_at` を足した。`private.db` に `auto_channels` を足した
- 2026-11-10：`voice_channels`（出入りを記録するボイスチャンネルの名前）を足した（ADR 0040）
- 2026-11-10：`attachment_names`（添付の元のファイル名。API の表の窓口には出さない）を足した（ADR 0045）
- 2026-11-10：`attachment_names` に `title`（添付の元の名前）を足した（ADR 0045 の追記）
