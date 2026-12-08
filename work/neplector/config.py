"""コミュニティごとの設定（data/neplector.toml）を読んで、形を確かめる（ADR 0012 判断2）。秘密の値は .env に置き、ここには書かない。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


class ConfigError(ValueError):
    """設定の誤り。メッセージは日本語で、誤っているキーの名前を含める。"""


@dataclass(frozen=True)
class Service:
    """サービスごとに決めた時刻に動かすサービス（ADR 0013・0015）。コミュニティが選んで入れる。サービス同士は依存しない。"""

    name: str                      # ログと運営者への知らせに出す名前
    command: tuple[str, ...]
    hours: tuple[int, ...]         # 動かす時刻（コミュニティの時刻。0〜23、小さい順）
    timeout_minutes: int = 10      # これを超えたら止めて、失敗として次へ進む
    forget: tuple[str, ...] = ()    # 忘れるコマンド（ADR 0019 判断4）。データを自分で持たないサービスは空


@dataclass(frozen=True)
class ApiSettings:
    """データの API（ADR 0025・0026・0031・0032・0033）。同じ機械の中（127.0.0.1）からだけつながる。
    入れたキーは、すべてを読める（キーや人ごとの許可は無い。0033）。"""

    port: int = 8787
    role: str = ""                     # このロールを今持っている人だけが、キーを作れて API に入れる（0032）。空なら誰も入れない
    bodies_from: date | None = None    # この日（コミュニティの時刻）から本文を返す（ADR 0028 判断1）。無ければ返さない
    # 見張りの目安（ADR 0041）。超えたら運営者に知らせる。止めない
    hourly_row_alert: int = 100_000    # 1人が1時間に取る行の数
    hourly_text_alert: int = 5_000     # 1人が1時間に取る本文の数
    daily_row_alert: int = 500_000     # 1人が1日に取る行の数
    daily_text_alert: int = 30_000     # 1人が1日に取る本文の数
    public_url: str = ""               # 外から使う住所。書くまで `/neplector key` は「準備中」と答える（ADR 0043）
    docs_url: str = ""                 # 開発者向けの説明の住所。`/neplector key` の画面に出す


@dataclass(frozen=True)
class AdminSettings:
    """見張りの管理画面（ADR 0054）。機械の中（127.0.0.1）で待ち、tailscale serve で Tailscale の中にだけ出す。
    tailscale_login と origin の両方を書くまで、画面は誰にも答えない（403）。"""

    port: int = 8788
    tailscale_login: str = ""          # 入れる Tailscale のアカウント（tailscale serve が付ける Tailscale-User-Login と比べる）
    origin: str = ""                   # tailscale serve の住所（https://機械の名前.….ts.net）。パスキーはこの住所に結び付く
    services: tuple[str, ...] = ()     # 動いているかを見る systemd のサービスの名前（機械ごとに違うので設定に書く）

    @property
    def rp_id(self) -> str:
        return self.origin.removeprefix("https://").split("/")[0].split(":")[0]


@dataclass(frozen=True)
class ImageSettings:
    """画像の中身を読む AI 係の受付（ADR 0063 判断3）。Neplector から見えるのは、受付の住所とモデル名だけ。
    worker_url が空なら、画像は読まない。**告知の追記を出すまで、worker_url を書かない**（ADR 0063・0042 判断2）。"""

    worker_url: str = ""                  # 受付の住所（http://箱の住所:8100）。AI 係の箱を替えたら、ここを書き換える
    text_model: str = "paddleocr"         # 写っている文字を読むモデル（元の大きさで読む）
    describe_model: str = "qwen3.5:4b"    # 種類と説明を読むモデル（受付が縮めた画像で読む）
    timeout_seconds: int = 600            # 1枚を待つ上限。受付は1枚ずつ読むので、ほかの画像を待つ時間も入る
    read_from: date | None = None         # この日（コミュニティの時刻）から後に貼られた画像を読む。始める日の3日前を書く（ADR 0063 判断7）。worker_url を書くなら要る


@dataclass(frozen=True)
class Server:
    """1つのサーバーで読むもの（ADR 0035 判断1）。"""

    guild_id: str
    forum_ids: tuple[str, ...] = ()
    channel_ids: tuple[str, ...] = ()
    voice_channel_ids: tuple[str, ...] = ()
    category_ids: tuple[str, ...] = ()   # この中のチャンネルを、新しいものも含めてすべて読む（ADR 0040）


@dataclass(frozen=True)
class Config:
    guild_id: str                  # 最初のサーバー。ほかのサーバーは extra_servers（設定の [[servers]]）
    forum_ids: tuple[str, ...] = ()
    channel_ids: tuple[str, ...] = ()
    utc_offset_hours: int = 9
    cycle_minutes: tuple[int, ...] = (0, 30)   # 1回の処理を動かす分（毎時。小さい順。ADR 0029）
    recheck_hour: int = 4
    text_days: int = 365
    settle_hours: int = 2
    max_span_hours: int = 24
    max_messages: int = 100
    log_channel_id: str | None = None
    backup_channel_id: str | None = None   # 毎日の写しを置く、管理者だけのチャンネル（ADR 0021）。無ければ写しを取らない
    backup_dir: str | None = None          # 毎時の写しを置く、別のディスクのフォルダ（ADR 0053）。無ければ置かない。data から見た場所か、/ から始まる場所
    admin_ids: tuple[str, ...] = ()
    excluded_ids: tuple[str, ...] = ()
    excluded_ids_file: str | None = None
    voice_channel_ids: tuple[str, ...] = ()
    quick_channel_ids: tuple[str, ...] = ()   # 応答先を1〜5分で読む（速報）チャンネル・フォーラム（ADR 0030 判断2）
    quick_quiet_seconds: int = 120            # 最後の発言からこれだけ静かになったら読む（連投が書き終わるのを待つ）
    quick_max_wait_seconds: int = 300         # 最初の未読からこれだけたったら、静かでなくても読む
    read_model: str = "claude-haiku-5-5"
    names_model: str = "claude-sonnet-5-5"
    services: tuple[Service, ...] = ()
    slash_commands: bool = False   # `/neplector optout`・`optin` を登録して受ける（切り替えのときに true にする。ADR 0018・0024）
    api: ApiSettings = ApiSettings()
    admin: AdminSettings = AdminSettings()
    images: ImageSettings = ImageSettings()
    extra_servers: tuple[Server, ...] = ()
    category_ids: tuple[str, ...] = ()          # 最初のサーバーのカテゴリ（ADR 0040）
    exclude_channel_ids: tuple[str, ...] = ()   # カテゴリの中でも読まないチャンネル（すべてのサーバーで）
    linked_categories: tuple[tuple[str, str], ...] = ()   # 同じ会話の組を探すカテゴリの組（ADR 0035 判断7・0048）
    service_webhook_ids: tuple[str, ...] = ()   # サービスの Webhook。発言を名前の末尾の <ID> の人の発言として数える（ADR 0061）
    hidden_ok_channel_ids: tuple[str, ...] = ()   # api.role の人に見えないと承知で読むチャンネル。「見えません」を知らせない（ADR 0064 判断4）

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.utc_offset_hours))

    @property
    def servers(self) -> tuple[Server, ...]:
        return (Server(self.guild_id, self.forum_ids, self.channel_ids, self.voice_channel_ids, self.category_ids), *self.extra_servers)

    @property
    def guild_ids(self) -> tuple[str, ...]:
        return tuple(server.guild_id for server in self.servers)

    @property
    def all_forum_ids(self) -> tuple[str, ...]:
        return tuple(channel for server in self.servers for channel in server.forum_ids)

    @property
    def all_channel_ids(self) -> tuple[str, ...]:
        return tuple(channel for server in self.servers for channel in server.channel_ids)

    def server_of(self, guild_id: str) -> Server | None:
        return next((server for server in self.servers if server.guild_id == guild_id), None)


_KNOWN_KEYS = {
    "guild_id",
    "forum_ids",
    "channel_ids",
    "utc_offset_hours",
    "cycle_minutes",
    "recheck_hour",
    "text_days",
    "settle_hours",
    "max_span_hours",
    "max_messages",
    "log_channel_id",
    "backup_channel_id",
    "backup_dir",
    "admin_ids",
    "excluded_ids",
    "excluded_ids_file",
    "voice_channel_ids",
    "quick_channel_ids",
    "quick_quiet_seconds",
    "quick_max_wait_seconds",
    "models",
    "services",
    "slash_commands",
    "api",
    "admin",
    "images",
    "servers",
    "category_ids",
    "exclude_channel_ids",
    "linked_categories",
    "service_webhook_ids",
    "hidden_ok_channel_ids",
}


def _check_servers(data: dict, guild_id: str, forum_ids: tuple[str, ...], channel_ids: tuple[str, ...], voice_channel_ids: tuple[str, ...]) -> tuple[Server, ...]:
    """[[servers]]：ほかのサーバー（ADR 0035 判断1）。サーバーとチャンネルは、どこにも重ねて書けない。"""
    value = data.get("servers", [])
    if not isinstance(value, list):
        raise ConfigError("neplector.toml の servers は、[[servers]] の形で書いてください")
    seen_guilds, seen_channels = {guild_id}, {*forum_ids, *channel_ids, *voice_channel_ids}
    servers: list[Server] = []
    for item in value:
        if not isinstance(item, dict) or not _is_digit_str(item.get("guild_id")):
            raise ConfigError("neplector.toml の [[servers]] の guild_id は、サーバーの ID を文字列（\"…\" で囲む）で書いてください")
        unknown = set(item) - {"guild_id", "forum_ids", "channel_ids", "voice_channel_ids", "category_ids"}
        if unknown:
            raise ConfigError(f"neplector.toml の [[servers]] に知らないキーがあります: {sorted(unknown)[0]}")
        server = Server(item["guild_id"], _check_id_list(item, "forum_ids"), _check_id_list(item, "channel_ids"), _check_id_list(item, "voice_channel_ids"), _check_id_list(item, "category_ids"))
        if server.guild_id in seen_guilds:
            raise ConfigError(f"neplector.toml のサーバー {server.guild_id} が重なっています")
        seen_guilds.add(server.guild_id)
        for channel in (*server.forum_ids, *server.channel_ids, *server.voice_channel_ids):
            if channel in seen_channels:
                raise ConfigError(f"neplector.toml のチャンネル {channel} が重なっています")
            seen_channels.add(channel)
        servers.append(server)
    return tuple(servers)


def _check_linked_categories(data: dict, servers: tuple[Server, ...]) -> tuple[tuple[str, str], ...]:
    """linked_categories：[["カテゴリの ID", "相手のサーバーのカテゴリの ID"], …]。どちらも、どこかのサーバーの category_ids に書いたもの。"""
    value = data.get("linked_categories", [])
    message = "neplector.toml の linked_categories は、[[\"カテゴリの ID\", \"相手のサーバーのカテゴリの ID\"]] の形で書いてください"
    if not isinstance(value, list):
        raise ConfigError(message)
    server_of = {category: server.guild_id for server in servers for category in server.category_ids}
    seen: set[str] = set()
    result: list[tuple[str, str]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2 or not all(_is_digit_str(category) for category in item):
            raise ConfigError(message)
        for category in item:
            if category not in server_of:
                raise ConfigError(f"neplector.toml の linked_categories の {category} は、どこかのサーバーの category_ids にも書いてください")
            if category in seen:
                raise ConfigError(f"neplector.toml の linked_categories の {category} が、2つ以上の組に入っています")
            seen.add(category)
        if server_of[item[0]] == server_of[item[1]]:
            raise ConfigError(f"neplector.toml の linked_categories の組 {item[0]}・{item[1]} は、同じサーバーのカテゴリです。別のサーバーのカテゴリを組にしてください")
        result.append((item[0], item[1]))
    return tuple(result)


def _is_digit_str(value: object) -> bool:
    return isinstance(value, str) and value.isdigit()


def _check_id_list(data: dict, key: str) -> tuple[str, ...]:
    if key not in data:
        return ()
    value = data[key]
    if not isinstance(value, list):
        raise ConfigError(f"neplector.toml の {key} は、配列で書いてください")
    for item in value:
        if not _is_digit_str(item):
            raise ConfigError(f"neplector.toml の {key} の中身は、数字だけの文字列（\"…\" で囲む）で書いてください")
    return tuple(value)


def _check_int(data: dict, key: str, minimum: int, maximum: int, default: int) -> int:
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"neplector.toml の {key} は、整数で書いてください")
    if not minimum <= value <= maximum:
        raise ConfigError(f"neplector.toml の {key} は、{minimum} 以上 {maximum} 以下で書いてください")
    return value


def _check_minutes(data: dict, key: str, default: tuple[int, ...]) -> tuple[int, ...]:
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, list) or not value:
        raise ConfigError(f"neplector.toml の {key} は、分（0〜59）の空でない配列で書いてください（例：[0, 30]）")
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or not 0 <= item <= 59:
            raise ConfigError(f"neplector.toml の {key} の中身は、0〜59 の整数で書いてください")
    if len(set(value)) != len(value):
        raise ConfigError(f"neplector.toml の {key} に、重なった分があります")
    return tuple(sorted(value))


def _check_channel_id(data: dict, key: str) -> str | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, str) or not value.isdigit():
        raise ConfigError(f"neplector.toml の {key} は、チャンネルの ID を文字列（\"…\" で囲む）で書いてください")
    return value


def _check_path(data: dict, key: str) -> str | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, str) or not value:
        raise ConfigError(f"neplector.toml の {key} は、空でない文字列で書いてください")
    return value


def _check_services(data: dict) -> tuple[Service, ...]:
    if "services" not in data:
        return ()
    value = data["services"]
    if not isinstance(value, list):
        raise ConfigError("neplector.toml の services は、テーブルの配列（[[services]]）で書いてください")
    result: list[Service] = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ConfigError("neplector.toml の services の中身は、テーブルで書いてください")
        for key in entry:
            if key not in ("name", "command", "hours", "timeout_minutes", "forget"):
                raise ConfigError(f"neplector.toml の services に、知らないキー {key} があります（name・command・hours・timeout_minutes・forget のどれか）")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("neplector.toml の services.name は、サービスの名前を空でない文字列で書いてください")
        if any(s.name == name for s in result):
            raise ConfigError(f"neplector.toml の services.name が重なっています（{name}）。サービスごとに違う名前にしてください")
        timeout = entry.get("timeout_minutes", 10)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 120:
            raise ConfigError("neplector.toml の services.timeout_minutes は、1 以上 120 以下の整数で書いてください")
        command = entry.get("command")
        if not isinstance(command, list) or not command:
            raise ConfigError("neplector.toml の services.command は、空でない配列で書いてください")
        for item in command:
            if not isinstance(item, str):
                raise ConfigError("neplector.toml の services.command の中身は、文字列で書いてください")
        if "hours" not in entry:
            raise ConfigError("neplector.toml の services.hours は、動かす時刻を配列で書いてください")
        hours_value = entry["hours"]
        if not isinstance(hours_value, list) or not hours_value:
            raise ConfigError("neplector.toml の services.hours は、空でない配列で書いてください")
        hours: list[int] = []
        for item in hours_value:
            if isinstance(item, bool) or not isinstance(item, int):
                raise ConfigError("neplector.toml の services.hours の中身は、整数で書いてください")
            if not 0 <= item <= 23:
                raise ConfigError("neplector.toml の services.hours の中身は、0〜23 の整数で書いてください")
            hours.append(item)
        if len(set(hours)) != len(hours):
            raise ConfigError("neplector.toml の services.hours に、重なった時刻があります")
        forget: tuple[str, ...] = ()
        if "forget" in entry:
            forget_value = entry["forget"]
            if not isinstance(forget_value, list) or not forget_value or not all(isinstance(item, str) for item in forget_value):
                raise ConfigError("neplector.toml の services.forget は、空でない文字列の配列で書いてください")
            forget = tuple(forget_value)
        result.append(Service(name, tuple(command), tuple(sorted(hours)), timeout, forget))
    return tuple(result)


def _check_models(data: dict) -> tuple[str, str]:
    if "models" not in data:
        return ("claude-haiku-5-5", "claude-sonnet-5-5")
    value = data["models"]
    if not isinstance(value, dict):
        raise ConfigError("neplector.toml の models は、テーブル（[models]）で書いてください")
    read = value.get("read", "claude-haiku-5-5")
    names = value.get("names", "claude-sonnet-5-5")
    if not isinstance(read, str) or not read:
        raise ConfigError("neplector.toml の models.read は、空でない文字列で書いてください")
    if not isinstance(names, str) or not names:
        raise ConfigError("neplector.toml の models.names は、空でない文字列で書いてください")
    return (read, names)


def _check_https(data: dict, key: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or (value and not value.startswith("https://")):
        raise ConfigError(f"neplector.toml の api.{key} は、https:// で始まる住所を文字列で書いてください")
    return value.rstrip("/")


def _check_api(data: dict) -> ApiSettings:
    if "api" not in data:
        return ApiSettings()
    value = data["api"]
    if not isinstance(value, dict):
        raise ConfigError("neplector.toml の api は、テーブル（[api]）で書いてください")
    for key in value:
        if key not in ("port", "role", "bodies_from", "hourly_row_alert", "hourly_text_alert", "daily_row_alert", "daily_text_alert", "public_url", "docs_url"):
            raise ConfigError(f"neplector.toml の api に、知らないキー {key} があります（port・role・bodies_from・hourly_row_alert・hourly_text_alert・daily_row_alert・daily_text_alert・public_url・docs_url のどれか）")
    port = _check_int(value, "port", 1024, 65535, 8787)
    role = value.get("role", "")
    if not isinstance(role, str) or (role and not role.strip()):
        raise ConfigError("neplector.toml の api.role は、ロールの名前を文字列（\"…\" で囲む）で書いてください")
    bodies_from = value.get("bodies_from")
    if bodies_from is not None and (not isinstance(bodies_from, date) or isinstance(bodies_from, datetime)):
        raise ConfigError("neplector.toml の api.bodies_from は、日付（例 2026-12-01。\"…\" で囲まない）で書いてください")
    return ApiSettings(port, role, bodies_from,
                       _check_int(value, "hourly_row_alert", 1, 100_000_000, 100_000),
                       _check_int(value, "hourly_text_alert", 1, 100_000_000, 5_000),
                       _check_int(value, "daily_row_alert", 1, 100_000_000, 500_000),
                       _check_int(value, "daily_text_alert", 1, 100_000_000, 30_000),
                       _check_https(value, "public_url"), _check_https(value, "docs_url"))


def _check_admin(data: dict, api_port: int) -> AdminSettings:
    if "admin" not in data:
        return AdminSettings()
    value = data["admin"]
    if not isinstance(value, dict):
        raise ConfigError("neplector.toml の admin は、テーブル（[admin]）で書いてください")
    for key in value:
        if key not in ("port", "tailscale_login", "origin", "services"):
            raise ConfigError(f"neplector.toml の admin に、知らないキー {key} があります（port・tailscale_login・origin・services のどれか）")
    port = _check_int(value, "port", 1024, 65535, 8788)
    if port == api_port:
        raise ConfigError("neplector.toml の admin.port は、api.port と別の番号にしてください（管理画面を API と同じ入り口に出さない）")
    login = value.get("tailscale_login", "")
    if not isinstance(login, str) or login != login.strip():
        raise ConfigError("neplector.toml の admin.tailscale_login は、Tailscale のアカウント（例 \"name@example.com\"）を文字列で書いてください")
    origin = value.get("origin", "")
    if not isinstance(origin, str) or (origin and (not origin.startswith("https://") or "/" in origin.removeprefix("https://").rstrip("/"))):
        raise ConfigError("neplector.toml の admin.origin は、https:// で始まる住所だけ（道は付けない）を文字列で書いてください")
    services = value.get("services", [])
    if not isinstance(services, list) or not all(isinstance(s, str) and s and s.replace("-", "").replace("_", "").replace(".", "").isalnum()
                                                 for s in services):
        raise ConfigError("neplector.toml の admin.services は、systemd のサービスの名前の配列（例 [\"neplector\", \"neplector-api\"]）で書いてください")
    return AdminSettings(port, login, origin.rstrip("/"), tuple(services))


def _check_images(data: dict) -> ImageSettings:
    if "images" not in data:
        return ImageSettings()
    value = data["images"]
    if not isinstance(value, dict):
        raise ConfigError("neplector.toml の images は、テーブル（[images]）で書いてください")
    for key in value:
        if key not in ("worker_url", "text_model", "describe_model", "timeout_seconds", "read_from"):
            raise ConfigError(f"neplector.toml の images に、知らないキー {key} があります（worker_url・text_model・describe_model・timeout_seconds・read_from のどれか）")
    url = value.get("worker_url", "")
    if not isinstance(url, str) or (url and (not url.startswith(("http://", "https://")) or url != url.strip())):
        raise ConfigError("neplector.toml の images.worker_url は、http:// か https:// で始まる受付の住所を文字列で書いてください")
    models = []
    for key, default in (("text_model", "paddleocr"), ("describe_model", "qwen3.5:4b")):
        model = value.get(key, default)
        if not isinstance(model, str) or not model.strip():
            raise ConfigError(f"neplector.toml の images.{key} は、空でない文字列で書いてください")
        models.append(model)
    read_from = value.get("read_from")
    if read_from is not None and (not isinstance(read_from, date) or isinstance(read_from, datetime)):
        raise ConfigError("neplector.toml の images.read_from は、日付（例 2027-03-10。\"…\" で囲まない）で書いてください")
    if url and read_from is None:
        raise ConfigError("neplector.toml の images.worker_url を書くときは、images.read_from（この日から後に貼られた画像を読む。始める日の3日前）も書いてください")
    return ImageSettings(url.rstrip("/"), models[0], models[1], _check_int(value, "timeout_seconds", 10, 3600, 600), read_from)


def load_config(path: Path) -> Config:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"設定ファイルが見つかりません: {path}")
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"neplector.toml を読めませんでした: {e}") from e

    for key in data:
        if key not in _KNOWN_KEYS:
            raise ConfigError(f"neplector.toml に知らないキーがあります: {key}")

    # guild_id
    if "guild_id" not in data:
        raise ConfigError("neplector.toml の guild_id は、サーバーの ID を文字列（\"…\" で囲む）で書いてください")
    guild_id = data["guild_id"]
    if not isinstance(guild_id, str) or not guild_id.isdigit():
        raise ConfigError("neplector.toml の guild_id は、サーバーの ID を文字列（\"…\" で囲む）で書いてください")

    forum_ids = _check_id_list(data, "forum_ids")
    channel_ids = _check_id_list(data, "channel_ids")
    category_ids = _check_id_list(data, "category_ids")
    exclude_channel_ids = _check_id_list(data, "exclude_channel_ids")
    if not forum_ids and not channel_ids and not category_ids:
        raise ConfigError("neplector.toml の forum_ids と channel_ids は、両方とも空にできません（category_ids があれば空でもよい）")

    utc_offset_hours = _check_int(data, "utc_offset_hours", -12, 14, 9)
    cycle_minutes = _check_minutes(data, "cycle_minutes", (0, 30))
    recheck_hour = _check_int(data, "recheck_hour", 0, 23, 4)
    text_days = _check_int(data, "text_days", 1, 365, 365)
    settle_hours = _check_int(data, "settle_hours", 1, 24, 2)
    max_span_hours = _check_int(data, "max_span_hours", 1, 168, 24)
    max_messages = _check_int(data, "max_messages", 10, 1000, 100)

    log_channel_id = _check_channel_id(data, "log_channel_id")
    backup_channel_id = _check_channel_id(data, "backup_channel_id")
    backup_dir = _check_path(data, "backup_dir")

    admin_ids = _check_id_list(data, "admin_ids")
    excluded_ids = _check_id_list(data, "excluded_ids")
    excluded_ids_file = _check_path(data, "excluded_ids_file")
    voice_channel_ids = _check_id_list(data, "voice_channel_ids")
    extra_servers = _check_servers(data, guild_id, forum_ids, channel_ids, voice_channel_ids)
    readable = {*forum_ids, *channel_ids, *(channel for server in extra_servers for channel in (*server.forum_ids, *server.channel_ids))}
    quick_channel_ids = _check_id_list(data, "quick_channel_ids")
    # カテゴリで読むサーバーがあれば、その中のチャンネル（設定に ID が無い）も書ける。速報が読むのは記録した発言だけなので、読んでいないチャンネルは AI に渡らない
    by_category = any(server.category_ids for server in extra_servers) or bool(category_ids)
    for channel_id in quick_channel_ids:
        if channel_id not in readable and not by_category:
            raise ConfigError(f"neplector.toml の quick_channel_ids の {channel_id} は、forum_ids か channel_ids にも書いてください")
    quick_quiet_seconds = _check_int(data, "quick_quiet_seconds", 30, 3600, 120)
    quick_max_wait_seconds = _check_int(data, "quick_max_wait_seconds", 60, 3600, 300)
    read_model, names_model = _check_models(data)
    services = _check_services(data)
    slash_commands = data.get("slash_commands", False)
    if not isinstance(slash_commands, bool):
        raise ConfigError("neplector.toml の slash_commands は、true か false で書いてください")
    api = _check_api(data)
    admin = _check_admin(data, api.port)
    images = _check_images(data)
    servers = (Server(guild_id, forum_ids, channel_ids, voice_channel_ids, category_ids), *extra_servers)
    linked_categories = _check_linked_categories(data, servers)
    service_webhook_ids = _check_id_list(data, "service_webhook_ids")
    hidden_ok_channel_ids = _check_id_list(data, "hidden_ok_channel_ids")
    for channel_id in hidden_ok_channel_ids:   # カテゴリで読むチャンネルは、見えなくなったら読むのをやめるので、ここに書く意味が無い
        if channel_id not in readable:
            raise ConfigError(f"neplector.toml の hidden_ok_channel_ids の {channel_id} は、forum_ids か channel_ids にも書いてください")

    return Config(
        guild_id=guild_id,
        forum_ids=forum_ids,
        channel_ids=channel_ids,
        utc_offset_hours=utc_offset_hours,
        cycle_minutes=cycle_minutes,
        recheck_hour=recheck_hour,
        text_days=text_days,
        settle_hours=settle_hours,
        max_span_hours=max_span_hours,
        max_messages=max_messages,
        log_channel_id=log_channel_id,
        backup_channel_id=backup_channel_id,
        backup_dir=backup_dir,
        admin_ids=admin_ids,
        excluded_ids=excluded_ids,
        excluded_ids_file=excluded_ids_file,
        voice_channel_ids=voice_channel_ids,
        quick_channel_ids=quick_channel_ids,
        quick_quiet_seconds=quick_quiet_seconds,
        quick_max_wait_seconds=quick_max_wait_seconds,
        read_model=read_model,
        names_model=names_model,
        services=services,
        slash_commands=slash_commands,
        api=api,
        admin=admin,
        images=images,
        extra_servers=extra_servers,
        category_ids=category_ids,
        exclude_channel_ids=exclude_channel_ids,
        linked_categories=linked_categories,
        service_webhook_ids=service_webhook_ids,
        hidden_ok_channel_ids=hidden_ok_channel_ids,
    )