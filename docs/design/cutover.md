# 本番機への切り替えの手順

**2026-11-16 に、この手順で切り替えた**（1〜5 まで。6 の HDD はまだ）。結果と、本番のふだんの操作は、いちばん下の「実施の記録」「本番の操作」。

今の Windows の PC から、IdeaPad（Debian 13）へ移す手順（ADR 0026 判断8・0038）。機械の準備（NeoInfra の文書）を発案者が終えたら、Claude が SSH で進める。
**同じ bot を2台で同時に動かさない**（記録が二重になる）。発案者の操作は「発案者」と書く。

使う道具：[deploy/setup-host.sh](../../deploy/setup-host.sh)・[deploy/neplector.service](../../deploy/neplector.service)・[deploy/neplector-api.service](../../deploy/neplector-api.service)・[deploy/compare_data.py](../../deploy/compare_data.py)

2026-11-09 に確かめたこと（WSL の Linux で、架空のデータ）：Python 3.13 と同じ版のライブラリで全テストが通る。`neplector-api.service` が本物の systemd で動く（`private.db`・`.env` は読めない、`shared.db` は書けない、外へつながらない）。
**まだ確かめていないこと**：`setup-host.sh` の base・tailscale・lockdown は、本物の Debian で初めて動かす。文法だけ確かめた。
**discord.py に移したあと（2026-11-10。ADR 0046）は、Linux でテストを通していない**（WSL の Python は 3.14 で、venv と pip が無い）。IdeaPad に入れた直後に、本物の Python 3.13 で全テストを通す（下の1の3）。

## 1. 機械を整える（まだ止めない）

1. コードを送る：今の PC の Git Bash で `git archive HEAD | ssh -i ~/.ssh/neplector_a ユーザー@住所 "mkdir -p ~/neplector-src && tar x -C ~/neplector-src"`（PowerShell のパイプはファイルの中身を壊すので使わない）
2. `sudo bash ~/neplector-src/deploy/setup-host.sh base`
3. `sudo bash ~/neplector-src/deploy/setup-host.sh install ~/neplector-src`
   続けて、**全テストを通す**：`cd ~/neplector-src/work && /opt/neplector/.venv/bin/python -m unittest discover -s tests`（テストは `/opt` には置かないので、送ったコードの側で動かす。discord.py・cryptography などが Debian 13 の Python 3.13 で動くことを、ここで初めて確かめる）。通らなければ、切り替えに進まない
4. `sudo bash ~/neplector-src/deploy/setup-host.sh tailscale` → **発案者**：IdeaPad で `sudo tailscale up` を打ち、出た URL をブラウザで開いてログインする。今の PC にも Tailscale を入れる。ADR 0027 判断3 の通行の許可を設定する
   - `sudo tailscale up` は Claude が SSH で打ってもよい。出た URL を、発案者が今の PC のブラウザで開く
   - **発案者**：Tailscale の管理画面（Machines）で、本番の機械の「Disable key expiry」を選ぶ。選ばないと、約半年でこの機械のつながりの期限が切れ、SSH で入れなくなる（そのときは IdeaPad のキーボードで `sudo tailscale up` を打ち直す）
5. Tailscale の住所で SSH し直してから `sudo --preserve-env=SSH_CONNECTION bash ~/neplector-src/deploy/setup-host.sh lockdown`（Tailscale 経由でないと断られる。`--preserve-env` は、どこからつないでいるかを `sudo` の先に伝えるため）。そのあと、家の LAN の住所では入れず、Tailscale の住所では入れることを確かめる
6. BIOS で、電源が戻ったら自動で起動する設定があるか確かめる（ADR 0038 の未決定）。無ければ、長い停電のあとは、7の知らせを見て手で電源を入れる
7. **外の見張りを置く**（ADR 0050 判断2）。**発案者**：healthchecks.io のアカウントを作り（二段階認証を有効にする）、見張りを1つ作る。間隔は 5分、猶予は 10分。知らせの先（メールかスマホ）を設定し、合図の URL を写す。
   Claude：`sudo bash ~/neplector-src/deploy/setup-host.sh heartbeat` を動かし、URL を1行で渡す（リポジトリにもタスクの文にも書かない）。本体はまだ動いていないので、合図は3の切り替えから届き始める
8. **kernel を確かめる**：`sudo bash ~/neplector-src/deploy/setup-host.sh check` と、[Debian の CVE のページ](https://security-tracker.debian.org/tracker/CVE-2026-98432)。その時点で新しい欠陥が無いかも見る（ADR 0038 判断2）

## 2. バックアップから戻す試し（まだ止めない）

本物の切り替えの前に、壊れたときの戻し方を試す（ADR 0026 判断6）。

1. 今の PC の写しを `neplector restore` で IdeaPad の一時的なフォルダに戻し、開けることと行数を確かめる
2. 試したフォルダを消す

## 3. 切り替え（発案者と一緒に。止まる時間は数分）

切り替えのあいだの発言は、次の取り込みが拾う。止まっていたことは `listening_periods` に残る（ADR 0020）。

**API を使っているサービスは、ここから5（公開）まで止まる**（ADR 0051）。切り替えると、今の PC の `http://127.0.0.1:8787` には何もいなくなり、IdeaPad の API は IdeaPad の中からしかつながらない。
今つないでいるのは NepSync（2つのサーバーの同期）。**5は、3からなるべく早く、遅くとも30日以内に行う**（変更の記録と忘れるものの一覧は30日で消える。それより長く止まると、サービスが続きを読めない）。
止まる時間を短くするため、**5の1（ドメインと Cloudflare のアカウント）は、3を始める前に済ませておく**のがよい。

1. **`data/neplector.toml` の `excluded_ids_file` の行を消す**。Neptalyst のフォルダにあるファイルを指しているので、そのままだと Linux で読めず、知らせの記録が止まる。2026-11-09 に確かめたとき、ファイルは空で、外れた人は0人（消しても外れる人はいない）
2. **発案者**：今の PC のタスクスケジューラで「Neplector\serve」と「Neplector\api」を**無効にしてから**終了する。見回りがあるので、無効にしないと5分以内に起き直す
3. 止まったことを確かめる：Discord で bot がオフラインになる。**タスクを終了しただけでは、Python のプロセスが残る**（2026-11-16：serve と api で2つずつ残り、API は 8787 番で待ち続けていた）。`-m neplector serve`・`-m neplector api` で動いているプロセスが無いこと、8787 番で待っているものが無いことを確かめ、残っていれば止める
4. `data` のうち、**要るものだけ**を送る（フォルダごと `-r data` で送らない。古い写し・試しの結果が一緒に行ってしまう）。`.env` も同じように送る（**中身を表示しない**）
   - 送るもの：`neplector.toml`・`private.db`・`shared.db`・それぞれの `-wal`（あれば。まだ本体に書き戻していない分が入っている）・`api` フォルダ（`*-shm` を除く）・`logs/api-access.jsonl`（問い合わせの記録。キーを最後に使った日と、今日の量の数え直しに使う）
   - 送らないもの：`backup-*`・`experiments`・`review-*.md`・`trial-labels.json`・`serve.lock*`・`*-shm`・`logs` のほかのファイル（Windows のタスクの出力。Linux では `journalctl` に出る）（2026-11-16 に今の PC の `data` を見て確かめた）
   - 送ったあと、両方の機械で `sha256sum` を取り、1つずつ同じであることを確かめる
5. 置く：`sudo rsync -a ~/neplector-data/ /opt/neplector/data/`・`sudo install -m 600 ~/neplector.env /opt/neplector/.env`・`sudo bash ~/neplector-src/deploy/setup-host.sh permissions`。ホームの写しは消す
6. **同じか確かめる**：今の PC と IdeaPad で `python compare_data.py <data のフォルダ>` を動かし、結果を見比べる（行数と指紋だけで、中身は出ない）
7. `sudo systemctl enable --now neplector neplector-api`（動かし、再起動のあとも自動で動くようにする。**ここまでは enable しない**：enable してあると、`data` を置いている途中でも動き出す）
8. `journalctl -u neplector -f` で、つながったこと・次の処理が通ることを見る。`sudo bash ~/neplector-src/deploy/setup-host.sh check` がすべて OK
9. **発案者**：見張りたいチャンネルで発言し、1秒ほどで記録されることを確かめる（`/v1/changes`）
10. **発案者**：healthchecks.io の画面で、合図が届いている（緑）ことを確かめる

過去の発言の新しい列は、2026-11-09 に今の PC で埋めた（`neplector backfill --since 2026-03-01 --no-reread`。37分・$0.0137）。切り替えのときには要らない。**`--no-reread` を付けないと、AI が全部読み直して費用がかかる**（前回は約 $3.51）

**戻すとき**：うまくいかなければ、IdeaPad の2つを止めて `disable` し、今の PC のタスクを有効にする。切り替えの後に増えた発言は、取り込みが Discord から拾い直す。

## 4. 仕上げ

1. `sudo bash ~/neplector-src/deploy/setup-host.sh finish`（設定のあいだの、パスワードなしの `sudo` を消す）。**5（公開）を同じ日に続けて行うなら、5のあとにする**（5にも管理者の操作が要る）。消したあとは `check` にも発案者のパスワードが要るので、`check` は消す直前に見る
2. `check` をもう一度。すべて OK
3. 今の PC の `data` と `.env` は、新しい機械が1週間動いて、写しが取れていることを確かめてから、発案者と相談して消す

## 5. API の公開（ドメインができてから。ADR 0026 判断4・0027 判断5）

1. **発案者**：ドメインを買う（2026-11-16 に Cloudflare で購入済み。ネームサーバーの変更は要らない）。Cloudflare のアカウントの二段階認証を有効にする。**これだけは3（切り替え）の前に済ませる**
   - API の住所は **`neplector.ドメイン`**（ADR 0051 判断4）。ドメインそのもの（ホームページなど）は Neplector と関係なく使える。**ホームページは IdeaPad に置かない**（ADR 0027：この機械から公開するのは API の住所だけ）
   - サブドメインは1段にする（`neplector.ドメイン`。`api.neplector.ドメイン` のように2段にすると、無料の証明書が効かない）
   - Security の Bots の画面で、Bot Fight Mode が切れていることを確かめる（下の3）
2. `cloudflared` を入れ、Tunnel を作る。`neplector.ドメイン` を `http://127.0.0.1:8787` へ向ける。**ほかの住所は公開しない**（2026-11-16 に行ったとおり）
   1. `sudo bash ~/neplector-src/deploy/setup-host.sh tunnel`（プログラム・専用のユーザー `cloudflared`・systemd の設定。まだ動かない）
   2. 管理者のユーザーで `cloudflared tunnel login`。出た URL を**発案者**がブラウザで開き、ドメインを選んで Authorize（URL は数分で切れる）。`~/.cloudflared/cert.pem` ができる
   3. `cloudflared tunnel create <tunnel の名前>`（`~/.cloudflared/<ID>.json` ができる。これが Tunnel の鍵）と `cloudflared tunnel route dns <tunnel の名前> neplector.ドメイン`（DNS に行が足される）
   4. 鍵を `/etc/cloudflared/<ID>.json` に置く（`sudo install -m 640 -o root -g cloudflared`）。同じ場所に `config.yml` を書く：`tunnel: <ID>`・`credentials-file: /etc/cloudflared/<ID>.json`・`ingress:` に「`hostname: neplector.ドメイン` → `service: http://127.0.0.1:8787`」と、最後に `service: http_status:404`（ほかの住所は 404）
   5. `sudo -u cloudflared cloudflared --config /etc/cloudflared/config.yml tunnel ingress validate` が OK
   6. **ホームの `cert.pem` と鍵の写しを消す**（`cert.pem` は、このドメインに Tunnel や DNS の行を足せる証明書。動かすのには要らない。鍵の写しは読み取り専用なので、`chmod u+w` してから `shred -u`）
   7. 下の3（回数の上限）を置いてから、`sudo systemctl enable --now cloudflared`。ここで公開される
3. Cloudflare で、問い合わせの回数の上限を置く（ADR 0051 判断2）
   - 上限は **「同じ IP から10秒に30回」より緩く**する（案：10秒に100回）。サービスは、ふだんから数十秒おきに問い合わせ、まとめて十数回送ることもある。家の IP は1つなので、発案者がほかの機械から確かめる分も一緒に数えられる
   - 置く場所：Security → WAF → Rate limiting rules。**無料の枠では、条件に住所（Hostname）を選べない**（2026-11-16 に画面で分かった。選べるのは URI Path など）。条件は「URI Path が `/v1/` で始まる」にする。API の道はすべて `/v1/` で始まる。同じドメインのほかの住所（ホームページなど）にも効くが、`/v1/` で始まる道が無ければ影響しない
   - **Browser Integrity Check を切る**（Security の Settings）。有効だと、Python の標準の道具（`urllib`）からの問い合わせが 403（error code: 1010）で止められる。開発者向けの案内の例がこの道具を使っている（2026-11-16 に外から確かめた。`curl`・`requests`・`aiohttp` は通った）
   - **Always Use HTTPS を有効にする**（SSL/TLS の Edge Certificates）。切れていると、`http://` でも API が応え、キーが暗号化されずに流れることがある
   - **Bot Fight Mode は有効にしない**。人でない問い合わせを止める機能で、サービスの問い合わせ（プログラムからの問い合わせ）が止められる。無料の枠では、API の住所だけ例外にできない
4. 外からの動作を確かめる：キーなしで 401、`/v1/texts` は設定のとおり
   - **プログラムからの問い合わせが通ること**も確かめる（ブラウザでなく、`curl` と Python から）。403 が返るときは、Cloudflare が止めている（Browser Integrity Check など）ので、API の住所だけ外す
   - `/v1/changes?wait=25` が、25秒待ってから 200 で返ること（途中で切られないこと）
5. 新しい場所からの知らせが届くことを確かめる（ADR 0041。自分のキーで外からつなぐと、DM が来る）
6. **設定の `[api] public_url` に住所を書き、`neplector` を動かし直す**。これで `/neplector key` の「準備中」が消え、`member` の人が自分でキーを作れる（ADR 0043）。告知は出し直さない
7. **API を使っているサービスの住所を変える**（ADR 0051 判断3）。今は NepSync：NepSync の `.env` の住所を `https://neplector.<ドメイン>` に変えて動かし直す（NepSync の `docs/design/operations.md`「Neplector が先に IdeaPad へ移るとき」。そちらには `api.<ドメイン>` と書いてあるが、住所は `neplector.<ドメイン>`）。つないだとき、初めての場所として運営者に DM が来る（ADR 0041。想定どおり）。伝えないと、サービスは止まったままになる

## 6. 2か所目の写し（HDD。ADR 0050 判断3・0053）

コードは書いた（2026-11-17。毎時と、外れた人の一覧が変わったときに、設定の `backup_dir` のフォルダへ置く）。**機械での作業は、まだ**。発案者と一緒に、次の順で行う。

**HDD を用意する**

1. **発案者**：HDD に残すもの（前の Windows のデータ）が無いことを確かめる。**ここで消すと戻せない**
2. `lsblk -o NAME,SIZE,MODEL,MOUNTPOINT` で HDD（約1TB。Debian が入っていない方）の名前を確かめ、発案者と声に出して照らし合わせる
3. `sudo mkfs.ext4 -L neplector-backup /dev/<HDD の名前>`
4. `/etc/fstab` に `LABEL=neplector-backup /srv/neplector-backup ext4 defaults,nofail,x-systemd.device-timeout=10s 0 2` を足し、`sudo mkdir -p /srv/neplector-backup && sudo mount /srv/neplector-backup`（`nofail`：HDD が壊れても起動を止めない）
5. `mountpoint /srv/neplector-backup` が「is a mountpoint」と答えるのを見て**から**、`sudo chown neplector:neplector-data /srv/neplector-backup && sudo chmod 700 /srv/neplector-backup`
   - つなぐ前に行うと、SSD の上のフォルダの持ち主が変わる。そうなると、HDD がつながっていないときに、SSD へ黙って写しを置いてしまう。つないだあとなら、変わるのは HDD の側だけ

**コードと設定を入れる**

6. コードを新しくする（下の「本番の操作」の「コードを新しくする」。`install` が新しい `neplector.service` も置く）。全テストを通す。`systemd-analyze verify /etc/systemd/system/neplector.service` が、`WantsMountsFor` と `ReadWritePaths` に文句を言わないことを見る
7. 設定に1行足す：`sudoedit /opt/neplector/data/neplector.toml` で `backup_dir = "/srv/neplector-backup"`。**`[api]` などの `[…]` の行より上**（`backup_channel_id` の近く）に書く。`[…]` より下に書くと、その表の中の設定と読まれて、起動しなくなる
8. `sudo systemctl restart neplector neplector-api`。次の分に、最初の写しが置かれる

**確かめる**

9. ログ（`sudo journalctl -u neplector -n 30`）に「写しを /srv/neplector-backup に置きました」。`sudo ls -l /srv/neplector-backup` に `neplector-backup-<日時>.bin` が1つ（持ち主 `neplector`・読めるのは持ち主だけ）
10. 戻す試し：`cd /opt/neplector/work && sudo -u neplector ../.venv/bin/python -m neplector restore --from /srv/neplector-backup --out /srv/neplector-backup/try` → 中の `shared.db` を開けることを見て、`sudo rm -r /srv/neplector-backup/try`（試しの先を HDD にするのは、サービスの外から `neplector` のユーザーが書ける場所がほかに無いため）
11. `sudo bash ~/neplector-src/deploy/setup-host.sh check` に「写しの HDD がつながっている」「HDD に、この2時間の写しがある」
12. 次の毎時0分のあとに、写しが2つになること
13. **再起動の試し**（`sudo reboot`）：戻ったあと、`mountpoint /srv/neplector-backup`・`systemctl is-active neplector`・次の写しが置かれること。置かれなければ、サービスが HDD より先に起動している（ADR 0053 の「まだ確かめていないこと」）
14. 7日後（最初の写しから）：いちばん古い写しが7日前より新しいこと（古いものが消えている）

**HDD が壊れた・外したとき**：Neplector は止まらない。運営者に「2か所目の写しを取れませんでした」が1回届き、毎時また試す。直すまで、写しは Discord の1日1回だけになる。

**HDD の写しから戻す**（SSD が壊れたとき）：戻す先の機械に Neplector のコードと `.env`（鍵 `NEPLECTOR_BACKUP_KEY`）を置き、HDD をつないで `python -m neplector restore --from <HDD の写しのフォルダ> --out <空のフォルダ>`。設定（`neplector.toml`）も写しの中から戻る。

## 7. 見張りの管理画面（ADR 0054）

コードは書いた（2026-11-17）。**機械での作業は、まだ**。

**発案者が先にすること**

1. Tailscale の管理画面（login.tailscale.com）の DNS の項目で、MagicDNS と HTTPS Certificates をオンにする
2. 自分の Tailscale のアカウント（ログインに使ったメールなど）と、本番の機械の住所（`tailscale status` か管理画面に出る `<機械の名前>.<名前>.ts.net`）を Claude に伝える

**機械で**

3. コードを新しくする（下の「本番の操作」。`install` が `neplector-admin.service` も置く）
4. `sudoedit /opt/neplector/data/neplector.toml` で、いちばん下に足す（`[admin]` より下に、ほかの設定を書かない）：
   ```
   [admin]
   tailscale_login = "<1のアカウント>"
   origin = "https://<機械の名前>.<名前>.ts.net"
   services = ["neplector", "neplector-api", "neplector-admin", "cloudflared"]
   ```
5. `sudo bash ~/neplector-src/deploy/setup-host.sh admin`（権限・起動・`tailscale serve`。ファイアウォールの穴は要らない）
6. `sudo systemctl restart neplector`（管理画面からの知らせを DM で送る形を読み込む）

**パスキーを登録する**（端末ごとに。携帯と PC など）

7. `cd /opt/neplector/work && sudo -u neplector-api ../.venv/bin/python -m neplector --data /opt/neplector/data admin passkey add` → 出た住所を、10分以内に、登録する端末（Tailscale につないだもの）で開き、「パスキーを作る」→ 指紋・顔・PIN
8. `https://<機械の名前>.<名前>.ts.net/` を開き、「パスキーで開く」で入れること。運営者に「パスキーを登録しました」の DM が届くこと

**確かめる**

9. `sudo bash ~/neplector-src/deploy/setup-host.sh check` に「管理画面が動いている」「外に向いて待っていない」「tailscale serve で出ている」「インターネットに出ていない」
10. PC から `curl -s -H 'Tailscale-User-Login: someone@example.com' https://<機械の名前>.<名前>.ts.net/ | head -c 300` でパスキーのページが返る（tailscale serve が見出しを本物に置き換えている）。機械の中で `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8788/` は 403
    - 2026-11-17 に実施済み。結果は ADR 0054 の「本番で確かめたこと」

**携帯を無くしたら**：`… admin passkey list` で ID を見て、`… admin passkey remove <ID の先頭8文字以上>`。止めた人を戻すのは、今までどおり機械の上の `neplector key unstop` でもできる。

## 本文を開く（告知のあと）

告知を投稿した日を `[api] bodies_from` に書き、`sudo systemctl restart neplector-api`（ADR 0037）。**告知を出すまで書かない**。

## 実施の記録（2026-11-16）

- 機械：IdeaPad。Debian 13、kernel 6.12.117-1。Tailscale の住所でだけ SSH できる
- 止まっていた時間：約40秒（15:42:21 に今の PC で停止 → 15:43:02 に IdeaPad で Discord に接続）
- データ：送った9つのファイルは `sha256sum` がすべて同じ。`compare_data.py` も同じ（54 の表・141,290 行）
- 確かめたこと：IdeaPad の Python 3.13 で全テスト（806 件）・写しから戻す試し・再起動のあとも自分で戻る・その場での記録（発言が同じ秒に記録された）・16:00 の定時の処理・外の見張りへの合図（**訂正 2026-11-17**：手で送った分だけ届いていた。自動の合図は、権限を絞った仮のユーザーの中で「動いているか」の確かめが失敗し、送らずに成功扱いで終わっていた。直して 2026-11-17 に自動の合図が届き始めた）
- 公開：`https://neplector.<ドメイン>`。キーなしで 401、`http://` は `https://` へ案内、Python の標準の道具からも通る。API を使っているサービス（NepSync）は 16:19 からつながり、25秒待つ問い合わせが 25秒おきに 200 で返っている。新しい場所の知らせ（DM）も届いた
- 本物の機械で見つけて直したこと（どれも `deploy/setup-host.sh` とこの手順に反映した）：`check` の誤報（pipefail）・`lockdown` が `sudo` の先でつなぎ元を見失う・コードを置いただけでサービスが起動しようとする・移したデータだと API が問い合わせの記録を書けない権限・`data` をフォルダごと送ると古い写しまで行く
- 残っていること：今の PC の `data` と `.env` を消す（4の3。1週間後に相談）・HDD への写し（6。コードは 2026-11-17 に書いた。機械での作業が残っている）・今の PC の無効にしたタスクと `scripts/` の片付け（2026-11-18 に消した）

## 本番の操作（切り替えのあと）

**2026-11-18 から、本番は Proxmox VE の上の VM-1 で動いている**（ADR 0057）。**土台と VM の枠（メモリ・ディスク・丸ごとの写し・通り道・更新）は、2026-11-19 から NeoInfra（別のリポジトリ）の担当**（決まりは NeoInfra の文書にある）。Neplector の担当は VM-1 の中だけ。今の PC（Tailscale につながっていること）から入る（PowerShell。Windows の ssh は `~\` を読めず「tilde_expand: No such user」になる）：

- VM-1（Neplector）：`ssh -i $env:USERPROFILE\.ssh\neplector_a <管理者>@<VM-1 の Tailscale の住所>`。下の表は、ここで打つ
- 土台：NeoInfra の担当。VM-1 のメモリやディスクを変えたいときは、NeoInfra の会話で頼む（土台の管理画面は `https://<土台の Tailscale の住所>:8006/`。見るだけ）
- 家の LAN からは、VM-1 に入れない。VM-1 から土台へも入れない（Tailscale の ACL。名札 `tag:neplector`・`tag:pve`）

`sudo` には発案者のパスワードが要る（Claude は打てない）。Claude に続けて作業させるときは、発案者が VM-1 で次の2行を打って一時的に許し、終わったら Claude が `check` を見てから `finish` で消す：

```
echo "neo ALL=(ALL) NOPASSWD:ALL" | sudo tee /etc/sudoers.d/90-setup
sudo chmod 440 /etc/sudoers.d/90-setup
```

| したいこと | 打つもの |
|---|---|
| 状態を確かめる | `sudo bash ~/neplector-src/deploy/setup-host.sh check` |
| 動いているかだけ見る（`sudo` なし） | `systemctl is-active neplector neplector-api cloudflared` |
| ログを見る | `sudo journalctl -u neplector -f`（API は `-u neplector-api`、管理画面は `-u neplector-admin`、公開は `-u cloudflared`） |
| 動かし直す | `sudo systemctl restart neplector`（API は `neplector-api`、管理画面は `neplector-admin`） |
| 設定を変える | `sudoedit /opt/neplector/data/neplector.toml` のあと、動かし直す |
| コードを新しくする | 上の1の1（`git archive`）で送り、`sudo bash ~/neplector-src/deploy/setup-host.sh install ~/neplector-src`、全テスト、`sudo systemctl restart neplector neplector-api`（管理画面を動かしていれば `neplector-admin` も） |
