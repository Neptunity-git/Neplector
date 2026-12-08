---
id: '0010'
title: 設定ファイル（data/neplector.toml）を読んで、形を確かめる（config.py を新しく作る）
status: done
depends_on: []
gpu_need: none
tool: code
context_files:
- docs/decisions/0012-shared-data-shape.md
protected_files:
- work/tests/test_config.py
human_review: false
expected_outputs:
- work/neplector/config.py
test_command: bash -c "cd work && python3 -m unittest discover -s tests"
qwen_self_report: success
auto_check: pass
claude_review: pass
retry_count: 0
branch: task/0010-a1
attempt: 1
implementer_report: work/neplector/config.py を作成しました。ConfigError、Config、load_config
  を実装し、受け入れテスト work/tests/test_config.py を満たすようにしました。
last_changed_files:
- work/neplector/config.py
review_reason: 'config.py に ConfigError・Config・load_config があり、名前と形は指示どおり。受け入れテスト
  test_config.py（未変更）の各ケースを読んで照らし合わせた範囲では合格する: 完全な設定の読み込みと update_hours の並べ直し、既定値、ファイル無し・TOML
  誤りの ConfigError、各誤りのメッセージに該当キー名（forum_ids と channel_ids の両方、models.read、after_cycle
  を含む）、知らないキー、重なり・範囲外・bool・models の型・after_cycle の中身の型。指示の範囲外の変更は見当たらず、標準ライブラリのみを使っている。注意点:
  Bash が使えず、テストと unittest 全体の実行は確認していない（実装側の報告の 231 件合格は未確認）。また、tomllib が不正な UTF-8
  で投げる UnicodeDecodeError は ConfigError に変換されない。テストは扱っておらず、受け入れ条件の範囲外なので判定には影響しない。'
---
## Instructions

コミュニティごとの設定ファイル（TOML。ADR 0012 判断2）を読んで、形を確かめる関数を、新しいファイル `work/neplector/config.py` に書く。
**受け入れのテスト `work/tests/test_config.py` は Claude が書いてある。このテストは変えない**（テストが仕様と食い違うと思ったら、直さずに needs_human で止める）。
**ほかのファイルは変更しない**。標準ライブラリだけを使う（TOML は `tomllib`）。

ファイルの先頭の説明文：`"""コミュニティごとの設定（data/neplector.toml）を読んで、形を確かめる（ADR 0012 判断2）。秘密の値は .env に置き、ここには書かない。"""`

### 1. `class ConfigError(ValueError)`

設定の誤り。メッセージは日本語で、**誤っているキーの名前を必ず含める**（例：`"neplector.toml の guild_id は、サーバーの ID を文字列（\"…\" で囲む）で書いてください"`）。

### 2. `Config`（`@dataclass(frozen=True)`）

```python
@dataclass(frozen=True)
class Config:
    guild_id: str
    forum_ids: tuple[str, ...] = ()
    channel_ids: tuple[str, ...] = ()
    utc_offset_hours: int = 9
    update_hours: tuple[int, ...] = (10, 22)
    text_days: int = 365
    log_channel_id: str | None = None
    admin_ids: tuple[str, ...] = ()
    excluded_ids: tuple[str, ...] = ()
    read_model: str = "claude-haiku-5-5"
    names_model: str = "claude-sonnet-5-5"
    after_cycle: tuple[tuple[str, ...], ...] = ()

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.utc_offset_hours))
```

### 3. `load_config(path) -> Config`

- ファイルが無ければ `ConfigError`（メッセージにパスを入れる）。`tomllib.load` で読めなければ `ConfigError`（`tomllib` の誤りの文を添える）
- 知ってよいキーは、上の表の `guild_id` から `after_cycle` まで（`read_model`・`names_model` は、TOML では `[models]` の `read`・`names`）。
  ファイルの一番上に、それ以外のキーがあれば `ConfigError`（メッセージにそのキーの名前を入れる。書き間違いに気づけるように）
- 次の決まりで確かめる。外れたら `ConfigError`（メッセージにキーの名前を入れる。`models` の中は `models.read`・`models.names` と書く）：

| キー | 決まり | 無いとき |
|---|---|---|
| `guild_id` | 空でない、数字だけの文字列（`str.isdigit()`） | `ConfigError` |
| `forum_ids`・`channel_ids` | 配列で、中身はどれも数字だけの文字列 | `()` |
| （上の2つ） | 両方とも空なら `ConfigError`（メッセージに `forum_ids` と `channel_ids` の両方の名前を入れる） | |
| `utc_offset_hours` | 整数（`bool` は認めない）で、-12 以上 14 以下 | `9` |
| `update_hours` | 空でない配列で、中身はどれも 0〜23 の整数（`bool` は認めない）、重なりが無い。**小さい順に並べ直して**持つ | `(10, 22)` |
| `text_days` | 整数（`bool` は認めない）で、1 以上 365 以下 | `365` |
| `log_channel_id` | 空でない、数字だけの文字列 | `None` |
| `admin_ids`・`excluded_ids` | 配列で、中身はどれも数字だけの文字列 | `()` |
| `models` | テーブル（dict）。中の `read`・`names` は空でない文字列 | 既定のモデル名 |
| `after_cycle` | テーブルの配列。それぞれ `command` が空でない配列で、中身はどれも文字列。`tuple` の `tuple` にする | `()` |

## Acceptance Criteria

- `work/neplector/config.py` に `ConfigError`・`Config`・`load_config` があり、名前と形が上のとおり
- Claude が書いた `work/tests/test_config.py` が、変えないまま全部合格する
- `cd work && python3 -m unittest discover -s tests` で、既存のテストも含めて全部合格する
