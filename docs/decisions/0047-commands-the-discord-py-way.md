# 0047: コマンドとキーの画面は、discord.py の流儀で書く（0046 判断1・3 の一部を置き換え）

- 日付: 2026-11-11
- 状態: 採用中（方針を変えたら、このファイルは書き換えず、新しい ADR を作ってここを「廃止（NNNN で置き換え）」にする）
- 関連: [0046](0046-discord-py-for-discord-communication.md)（discord.py に移す）、[0024](0024-switchover-commands-and-service-times.md) 判断3（すぐ「考え中」、専用のスレッドで処理）、[0043](0043-key-command-says-when-ready.md)（`/neplector key` の画面）

## きっかけ

0046 では、コマンドの画面（`command_desk.py`・`key_desk.py`）を、Discord の返事の形の辞書のまま残し、`discord_replies.py` がその辞書を discord.py の部品に組み直して送ることにした。移行は終わったが、次のように discord.py の仕組みを迂回する部分が残った：

- 画面を Discord の番号（`{"type": 17}` など）で作り、discord.py の部品に組み直し、discord.py がまた番号に戻して送る
- CommandTree は登録にだけ使い、呼び先は何もしない。コマンドは `on_interaction` で受け、別のスレッドに渡す
- 送る画面は、discord.py に処理させないよう、送る前に止める。返事のために、受けたコマンドを token で預かる

発案者：discord.py の流儀に従うよう、先輩に言われそう。

記録・頼みごと（0046 の変換係）は、アプリ全体（約8,700行）を async に書き直すことになるので、今のままにする。コマンドの画面は、関わるのが約480行で、記録に触らない。迂回がいちばん目立つのもここで、コマンドを足すたびに同じ書き方が広がる。

## 判断1: コマンドとキーの画面は、discord.py の流儀で書く

**決めたこと**：

- `/neplector` は `app_commands.Group` を継承したクラスに置き、`optout`・`optin`・`key` は `@app_commands.command` の呼び先で処理する
- キーの画面は、discord.py の部品（`LayoutView`・`Container`・`TextDisplay`・`Section`・`Separator`・`ActionRow`）で直接作る
- ボタンは `DynamicItem`（custom_id の形からボタンを作り直す discord.py の仕組み）にする。押されたときの処理は、ボタンの `callback` に書く。custom_id の形（`nkey:show:…` など）は今と同じなので、開いたままの画面のボタンも押せる。画面を覚えておかなくてよいので、serve を再起動したあとも押せる
- 名前の入力欄は `discord.ui.Modal` を継承したクラスにし、`on_submit` で処理する
- `discord_replies.py`（辞書を部品に組み直す係）と、受けたコマンドを token で預かる仕組みは無くす

**変えないこと**：

- 画面の中身と決まり（0043）。使える人の確かめ方、準備中の出し方、キーを1回だけ見せること
- 最初の返事を受けてすぐ出し（Discord は3秒以内を求める）、DB の読み書きはコマンド専用のスレッド1本で順に行うこと（0024 判断3）。discord.py の流れの中で DB を待たない
- 外れる・戻るの決まり（`commands.py`）。引数を、Discord の辞書から、サーバー・人・サブコマンドの値に変えるだけ

**検討した選択肢**：

- 案A（採用）：コマンドの部分だけを流儀どおりにする
- 案B（却下）：今のまま（0046 のまま）。動いてはいるが、迂回が残り、コマンドを足すたびに広がる
- 案C（却下）：記録・頼みごとも含めて、アプリ全体を discord.py の流儀にする。0046 案B と同じ理由で却下

**引き受けること**：

- `key_desk.py` と `command_desk.py` が discord.py を読み込む。テストは discord.py が入った環境で動く（`requirements.txt` に入っている）
- 名前の入力欄を開いたまま serve を再起動すると、その入力は届かない（discord.py は、開いている入力欄を覚えていて、再起動で忘れる）。もう一度ボタンから開けばよい。入力欄は、開いてから15分で discord.py が忘れる
- 前の形の画面（選択肢でキーを選ぶ。0043 で Components V2 にする前）の選択肢は、もう答えない。まだ外に公開しておらず（`api.public_url` が未設定）、画面を開いたのは運営者だけ

## 用語メモ

- 流儀：そのライブラリの説明書や例が前提にしている書き方。ほかの人が読んで、すぐ分かる
- 呼び先（コールバック）：「コマンドが打たれたら」「ボタンが押されたら」discord.py が呼ぶ関数
- DynamicItem：ボタンの custom_id の形（例：`nkey:show:abc`）を決めておくと、押されたときに discord.py がそこからボタンを作り直して、呼び先を呼ぶ仕組み
