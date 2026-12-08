# 運営ルール・規約：Neplector

チーム共通の規約（開発プロセス、ADR形式、タスクのステータス設計、リトライ規則、
ブランチ運用、自律運用）は teamNeo の `docs/conventions.md` に従う。

## Qwen への作業依頼（Claude が行う）

- Qwen（ローカル実装担当）への指示は、**発案者が直接行わない**。Claude が
  タスク分解・実行・結果確認までを代行する
- タスクは `tasks/` に、teamNeo の `templates/task.md` の形式で1タスク1ファイル
  で作る。Qwen が1回で完結できる小さい粒度（数分で終わる程度）に分解する
- GPU を実際に使う処理（レンダリング、ライトマップベイク、EEVEE 等）は
  `gpu_need: exclusive`、それ以外は `gpu_need: none` にする
- Qwen に読ませたい docs は `context_files` に書き、**コミットしておく**
  （Qwen は main にコミット済みの内容を見る）
- `work/` は Qwen の作業場所。人が `work/` を直接編集したら、自律運用を始める前に
  コミットしておく（未コミットだと Qwen の成果物のマージと衝突するため、ループが
  このプロジェクトをスキップする）

## コマンド（WSL の bash で、teamNeo のディレクトリに移動してから）

```bash
cd <teamNeo のフォルダ>
python3 -m orchestrator status  <Neplector のフォルダ>                  # タスクの状態一覧
python3 -m orchestrator run     <Neplector のフォルダ> tasks/<ファイル名>  # 1件だけ最後まで流す
python3 -m orchestrator loop    <Neplector のフォルダ> --until 07:00    # 自律運用（複数プロジェクト可）
python3 -m orchestrator approve <Neplector のフォルダ> <タスクID>         # 人間の最終承認 → main へマージ
python3 -m orchestrator retry   <Neplector のフォルダ> <タスクID> --note "やり直しの指示"
python3 -m orchestrator triage  <Neplector のフォルダ> <タスクID>        # 止まったタスクを Claude に見直させる
python3 -m orchestrator resolve <Neplector のフォルダ> <タスクID> --note "何をどう直したか"  # main で直接直して完了にする
```

## 朝の確認（Claude が発案者と一緒に行う）

- `logs/run-report_*.md`（実行レポート）を読み、`verifying`（確認待ち）と
  `blocked`（止まっている）タスクを発案者に報告する
- `verifying` はブランチの差分を確認し、発案者の了承を得て `approve` する
- `blocked` は原因を読み、タスクの指示を直して `retry` するか、タスクを分解し直す

## teamNeo のお知らせ

teamNeo の `docs/changes.md` を確認済みの日付：2026-12-08

## このプロジェクト固有の規約

- コードは `work/neplector/`、テストは `work/tests/`。テストは `cd work && python3 -m unittest discover -s tests` で動く。
  ただし WSL の `python3` には `requirements.txt` の部品が無いので、WSL では専用の置き場 `~/.venvs/neplector` の Python を使う。
  タスクの `test_command` は `bash -c "cd work && ~/.venvs/neplector/bin/python -m unittest discover -s tests"`（2026-11-17 から。`requirements.txt` を変えたら、WSL で `~/.venvs/neplector/bin/python -m pip install -r requirements.txt` を流し直す）
- テストは、ネットワークにも実際の Discord・AI にも触れない。通信の部分は、関数の引数で偽物に差し替えられる形にする
- 秘密の値（`.env` の Discord の bot のトークン・AI の API キー）は、Claude が直接扱う。Qwen の作業場所・`context_files` に入れない
- `shared.db` の表の形を変えたら、`meta` の `schema_version` を上げ、`docs/design/schema-changes.md` に変更点を書く（サービスが読んでいるため）
- AI への指示文を変えたら、指示の版（`prompt_version`）を上げる（ADR 0002 判断3）
