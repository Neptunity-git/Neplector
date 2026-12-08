# 監視項目：Neplector

月1回の「チーム点検」でClaudeが確認する項目。

## 実装モデル

- 読み取り：Claude Haiku 5.5（`claude-haiku-5-5`）。新しい Haiku が出たら、料金・挙動の違いを確かめる（ADR 0002）
- 話題の名前の整理：Claude Sonnet 5.5（`claude-sonnet-5-5`）
- Anthropic の API の規約（入出力を学習に使わない・保存期間）が変わっていないか（ADR 0002 判断1）

## このプロジェクトで使うツール・ライブラリ

- Python 3.11 以上（`tomllib`・`sqlite3` は標準ライブラリ）
- `anthropic`（AI の SDK）：大きな版の更新（破壊的な変更）が出ていないか
- `discord.py`（Discord とのやりとり。ADR 0046。版は 2.7.1 に固定）：新しい版で、使っている公開の部品・イベントが変わっていないか（[design/discord-py-mapping.md](design/discord-py-mapping.md)）
- Discord の API：ゲートウェイ・REST の版（今は v10）、特別な権限（MESSAGE_CONTENT・GUILD_MEMBERS）の扱いが変わっていないか

## 互換性（GPU / CUDA / llama.cpp など）

- GPU は使わない（読み取りは API。Qwen は開発の作業だけ）
