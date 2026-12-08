# AI 係の箱と受付の操作

画像を読む AI 係（ADR 0063）の箱の中で、Neplector が受け持つ部分の置き方と操作。
箱そのもの（LXC 104 `neplector-ai`。メモリ・ディスク・GPU・ファイアウォール・通り道）は NeoInfra の担当
（NeoInfra の ADR 0008、頼みは `NeoInfra/requests/`）。

## 箱の中のもの

| もの | 場所 | 誰の |
|---|---|---|
| 受付（`work/ai_worker/`） | `/home/neplector-ai/app/ai_worker/` | Neplector |
| 受付の設定 | `/home/neplector-ai/ai_worker.json` | Neplector |
| 受付の登録（systemd） | `/etc/systemd/system/ai-worker.service`（もとは `deploy/ai-worker.service`） | Neplector |
| Python と PaddleOCR | `/home/neplector-ai/venv`（PaddleOCR のモデルは `~/.paddlex`） | Neplector |
| Ollama（`qwen3.5:4b` ほか） | `ollama` ユーザー・`127.0.0.1:11434` だけで待つ | Neplector |
| NVIDIA の部品・ファイアウォール | apt で入れない・`/etc/nftables.conf` | NeoInfra |

- 受付は **箱の Tailscale の住所 `<AI 係の住所>` の 11434 番**で待つ。NeoInfra が VM-1（`<VM-1 の住所>`）からだけ開けた番号。
  Ollama は同じ番号を `127.0.0.1` で待つので、ぶつからない。Neplector の設定の `[images] worker_url` は `http://<AI 係の住所>:11434`
- 受付の設定（今）：`{"listen_host": "<AI 係の住所>", "listen_port": 11434}`。ほかは既定の値（`num_thread` 4・`max_pixels` 100万・`timeout_seconds` 600。項目は `work/ai_worker/settings.py`）
- 受付は、画像と返した文を書き残さない。ログに出るのは、モデル名・枚数・大きさ・状態・かかった秒だけ

## 入り方

```
ssh -i ~/.ssh/neplector_ai neplector-ai@<AI 係の住所>
```

`sudo` には発案者のパスワードが要る。Claude に続けて作業させるときは、発案者が箱で次の2行を打って一時的に許し、
終わったら Claude が `sudo rm /etc/sudoers.d/90-setup` で消す：

```
echo "neplector-ai ALL=(ALL) NOPASSWD:ALL" | sudo tee /etc/sudoers.d/90-setup
sudo chmod 440 /etc/sudoers.d/90-setup
```

## 操作

| したいこと | 打つもの |
|---|---|
| 動いているかだけ見る（`sudo` なし） | `systemctl is-active ai-worker ollama`・`curl -s http://<AI 係の住所>:11434/health` |
| ログを見る | `journalctl -u ai-worker -f`（Ollama は `-u ollama`） |
| 動かし直す | `sudo systemctl restart ai-worker` |
| 設定を変える | `~/ai_worker.json` を書き換えて、動かし直す（知らない項目があると起動しない） |
| コードを新しくする | 今の PC の Neplector のフォルダで `git archive HEAD:work ai_worker \| ssh -i ~/.ssh/neplector_ai neplector-ai@<AI 係の住所> 'rm -rf ~/app && mkdir -p ~/app && tar x -C ~/app'` のあと、動かし直す |
| 登録を新しくする | `deploy/ai-worker.service` を `/etc/systemd/system/` に写し、`sudo systemctl daemon-reload` のあと、動かし直す |

## 置いたときの記録

- 2026-12-05：受付を置いた。箱の中から、作った画像（買い出しのメモ・レシート）で、文字（PaddleOCR）0.5秒・説明（4B）13〜15秒。VM-1 から `/health` が届き、8100 番は届かないことを確かめた。systemd に登録し、箱を再起動しても受付と Ollama がひとりでに動き出すことを確かめた
