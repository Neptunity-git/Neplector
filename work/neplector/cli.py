"""コマンドの入口：`python -m neplector serve`（常駐）・`cycle`（1回の処理を今すぐ）・`members`（メンバー・ロール・イベントの記録を今すぐ）・
`backup`／`restore`／`backup-key`（バックアップ。ADR 0021）。

設定は data/neplector.toml、秘密の値（DISCORD_BOT_TOKEN・ANTHROPIC_API_KEY。members は DISCORD_BOT_TOKEN だけ）は .env（プロジェクトの一番上）から読む。
秘密の値は表示しない。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .cycle import CycleResult

ROOT = Path(__file__).resolve().parents[2]


def summarize(result: CycleResult, cost_usd: float | None) -> tuple[str, str]:
    """処理の結果を、ログの1行（絵文字, 本文）にする。誰の名前も ID も入れない。"""
    if result.status != "ok":
        return "❌", f"処理に失敗しました（{result.error}）"
    cost = "不明" if cost_usd is None else f"${cost_usd:.4f}"
    text = f"処理が終わりました（読んだ会話 {result.conversations}・読めなかったもの {result.failed}・費用 {cost}）"
    return ("⚠️" if result.failed else "✅"), text


def needs_admin_notice(result: CycleResult) -> bool:
    """運営者に DM で知らせるか：処理の失敗（requirements の「運用」）。サービスの失敗は report_service_failure で知らせる。"""
    return result.status != "ok"


def notify_admins(client, admin_ids, icon: str, text: str) -> list[str]:
    """運営者に DM を送る。送れなかった人の ID を返す（例外は出さない。知らせが送れなくても、処理は止めない）。"""
    unsent: list[str] = []
    for user_id in admin_ids:
        try:
            client.post_message(client.open_dm(user_id), f"{icon} Neplector：{text}", silent=False)
        except Exception:  # noqa: BLE001
            unsent.append(user_id)
    return unsent


def cycle_and_report(private, shared, config, client, now: datetime, recheck_days: int, quiet_when_idle: bool = False,
                     out=print) -> CycleResult:
    """1回の処理をして、結果を表示し、ログのチャンネルに書き、失敗なら運営者に DM で知らせる。
    quiet_when_idle：読んだ会話が無く、失敗も無いときは、ログのチャンネルに書かない（常駐で30分ごとに動かすとき）。"""
    from .activity_log import post_log
    from .cycle import run_cycle
    from .fetch import make_fetch
    from .llm import Usage, make_claude_llm

    read_usage, names_usage = Usage(), Usage()
    result = run_cycle(
        private, shared, config, now,
        make_fetch(client, config, now, recheck_days=recheck_days, log=out,
                   tell=lambda text: tell_admins(client, config, "⚠️", text, out)),
        make_claude_llm(config.read_model, usage=read_usage),
        make_claude_llm(config.names_model, usage=names_usage),
        [(read_usage, config.read_model), (names_usage, config.names_model)],
        tell=lambda text: tell_admins(client, config, "⚠️", text, out),
    )
    costs = [read_usage.cost_usd(config.read_model), names_usage.cost_usd(config.names_model)]
    icon, text = summarize(result, None if None in costs else sum(costs))
    out(f"{icon} {text}")
    if read_usage.truncated or read_usage.refused:
        out(f"AI の返事の打ち切り {read_usage.truncated}回・拒否 {read_usage.refused}回")
    idle = result.status == "ok" and result.conversations == 0 and icon == "✅"
    if config.log_channel_id and not (quiet_when_idle and idle):
        post_log(client, config.log_channel_id, icon, text)
    if needs_admin_notice(result):
        unsent = notify_admins(client, config.admin_ids, icon, text)
        if not config.admin_ids:
            out("運営者（admin_ids）が設定に無いので、DM では知らせていません")
        elif unsent:
            out(f"運営者 {len(unsent)}人に DM を送れませんでした")
    if result.status == "ok":   # 外れた人を反映し終えてから読む
        report_missed(private, shared, config, client, out)
        read_images_and_report(private, shared, config, client, now, out)
    return result


def report_missed(private, shared, config, client, out=print) -> None:
    """取り込みで遅れて記録された（知らせで取りこぼした）発言・スレッドを数え、あれば運営者に知らせる（ADR 0066）。
    回数の上限は置かない（判断2）。数えるのに失敗しても、処理の結果は変えない。"""
    from .missed_events import describe_missed, find_missed
    from .private_state import excluded_ids

    try:
        line = describe_missed(find_missed(private, shared, excluded_ids(private) | set(config.excluded_ids)))
    except Exception as e:  # noqa: BLE001（数えられなくても、ほかの処理を止めない。確かめたところは進まないので、次の回にまた見る）
        out(f"⚠️ 取りこぼしを数えられませんでした（{type(e).__name__}）。次の回にまた試します")
        return
    if line is None:
        return
    out(f"{line[0]} {line[1]}")
    tell_admins(client, config, *line, out=out)


def read_images_and_report(private, shared, config, client, now: datetime, out=print) -> None:
    """1回の処理のあとに画像を読み（ADR 0063 判断4）、何かあればログのチャンネルに書く。失敗しても、処理の結果は変えない。"""
    from .activity_log import post_log
    from .image_step import describe_result, read_images
    from .llm import make_image_llm
    from .private_state import excluded_ids

    images = config.images
    if not images.worker_url:
        return
    try:
        outcome = read_images(
            private, shared, config, client, excluded_ids(private), now,
            make_image_llm(images.worker_url, images.text_model, timeout=images.timeout_seconds),
            make_image_llm(images.worker_url, images.describe_model, json_mode=True, timeout=images.timeout_seconds),
        )
        line = None if outcome is None else describe_result(*outcome)
    except Exception as e:  # noqa: BLE001（画像の失敗で、ほかの処理を止めない。読めなかった分は表に残り、次の回に読む）
        line = ("⚠️", f"画像を読めませんでした（{type(e).__name__}）。次の回にまた試します")
    if line is None:
        return
    out(f"{line[0]} {line[1]}")
    if config.log_channel_id:
        post_log(client, config.log_channel_id, *line)


def tell_admins(client, config, icon: str, text: str, out=print) -> None:
    """ログのチャンネルに書き、運営者に DM で知らせる（サービスの失敗など。ADR 0013 判断3）。"""
    from .activity_log import post_log

    if config.log_channel_id and not post_log(client, config.log_channel_id, icon, text):
        out("ログのチャンネルに書けませんでした")
    unsent = notify_admins(client, config.admin_ids, icon, text)
    if not config.admin_ids:
        out("運営者（admin_ids）が設定に無いので、DM では知らせていません")
    elif unsent:
        out(f"運営者 {len(unsent)}人に DM を送れませんでした")


def record_roster(client, shared, config, excluded: set[str], now: datetime) -> str:
    """メンバー・ロール・Discord のイベントを取って記録し、ログの1行を返す（ADR 0014）。"""
    from .events import record_events
    from .members import record_members
    from .server_facts import record_server_facts

    lines = []
    for number, server in enumerate(config.servers):   # 最初のサーバーを先に（名前などを決める）
        guild_id = server.guild_id
        changes = record_members(shared, client.list_guild_members(guild_id), client.list_roles(guild_id), guild_id, excluded, now, first_server=number == 0)
        record_server_facts(client, shared, guild_id, server.voice_channel_ids)
        recorded = [name for name, done in (("メンバー", changes.membership_recorded), ("ロール", changes.roles_recorded)) if done]
        events = [{**event, "guild_id": guild_id} for event in client.list_scheduled_events(guild_id)]
        interested = {str(e["id"]): client.list_event_users(guild_id, str(e["id"])) for e in events}
        count = record_events(shared, events, interested, excluded)
        lines.append(f"メンバー {changes.members}人・ロール {changes.roles}（{'・'.join(recorded) + 'の変化を記録しました' if recorded else '前回と同じ'}）"
                     f"・イベント {count}件")
    return " / ".join(lines)


def run_service_command(command: list[str], **options) -> subprocess.CompletedProcess:
    """サービスのコマンドを動かす（subprocess.run と同じ形）。秘密の値は環境変数で渡さない（ADR 0023）。"""
    from .env import env_for_services

    return subprocess.run(command, env=env_for_services(ROOT / ".env"), **options)


def _env_value(path: Path, key: str) -> str | None:
    """.env の1つの値（環境変数には入れない）。"""
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and name.strip() == key:
            return value.strip().strip("\"'")
    return None


def _load(args: argparse.Namespace, keys: tuple[str, ...]):
    """.env と設定を読む。足りなければ、理由を表示して None。"""
    from .config import ConfigError, load_config
    from .env import load_env

    # 検証用など、別の data のフォルダには、そのフォルダの .env を先に読む。
    # 別のフォルダが自分の token を持たないのに、本番の bot でつながることがないようにする
    data = Path(args.data)
    load_env(data / ".env")
    if "DISCORD_BOT_TOKEN" in keys and data.resolve() != (ROOT / "data").resolve():
        token = os.environ.get("DISCORD_BOT_TOKEN")
        if not token:
            print(f"{data} は本番と別のフォルダなので、そのフォルダの .env に DISCORD_BOT_TOKEN が要ります", file=sys.stderr)
            return None
        if token == _env_value(ROOT / ".env", "DISCORD_BOT_TOKEN"):
            print(f"{data} の .env の token が本番と同じです。別のアプリの token を使ってください", file=sys.stderr)
            return None
    load_env(ROOT / ".env")
    missing = [key for key in keys if not os.environ.get(key)]
    if missing:
        print(f"{'・'.join(missing)} が .env にありません", file=sys.stderr)
        return None
    try:
        return load_config(Path(args.data) / "neplector.toml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        return None


def cmd_cycle(args: argparse.Namespace) -> int:
    from .bot import connected
    from .db import open_private, open_shared
    from .fetch import RECHECK_DAYS
    from .serve import INTENTS

    config = _load(args, ("DISCORD_BOT_TOKEN", "ANTHROPIC_API_KEY"))
    if config is None:
        return 2
    data = Path(args.data)
    with connected(os.environ["DISCORD_BOT_TOKEN"], INTENTS) as client:   # そのあいだだけゲートウェイにつなぐ（ADR 0046 判断3）
        result = cycle_and_report(open_private(data / "private.db"), open_shared(data / "shared.db"), config,
                                  client, datetime.now(timezone.utc), RECHECK_DAYS)
    return 0 if result.status == "ok" else 1


def cmd_members(args: argparse.Namespace) -> int:
    """サーバーのメンバーとロール、Discord のイベントを取り、名簿に書く（ADR 0014。常駐の serve は1回の処理ごとにこれも行う）。"""
    from .bot import connected
    from .db import open_private, open_shared
    from .discord_requests import DiscordError
    from .private_state import excluded_ids, read_excluded_file
    from .serve import INTENTS

    config = _load(args, ("DISCORD_BOT_TOKEN",))
    if config is None:
        return 2
    data = Path(args.data)
    excluded = excluded_ids(open_private(data / "private.db")) | set(config.excluded_ids)
    if config.excluded_ids_file:
        excluded |= read_excluded_file((data / config.excluded_ids_file).resolve())
    try:
        with connected(os.environ["DISCORD_BOT_TOKEN"], INTENTS) as client:
            print(record_roster(client, open_shared(data / "shared.db"), config, excluded, datetime.now(timezone.utc)))
    except DiscordError as error:
        if error.status == 403 or "intents" in str(error):
            print("メンバーの一覧を取れません。Discord の Developer Portal で、bot の「Server Members Intent」をオンにしてください", file=sys.stderr)
            return 1
        raise
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """常駐する（docs/design/serve.md）。止めるときは Ctrl+C（Linux では systemd が止める）。"""
    # 後から動く処理で使うものも、ここで読み込む。動いているあいだにコードを書き換えても、古いものと新しいものが混ざらない
    from . import activity_log, bot_client, events, fetch, members, server_facts  # noqa: F401
    from .backup import KEY_ENV, run_backup, run_local_backup
    from .bot import FatalGateway, Gateway
    from .command_desk import CommandDesk
    from .key_desk import KeyDesk
    from .cycle import run_service
    from .forget import deliver_forgets, mirror_forgets, open_forget_log
    from .db import open_private, open_shared
    from .discord_requests import DiscordRequests
    from .llm import Usage, make_claude_llm
    from .reply_reader import QuickReader
    from .serve import INTENTS, AlreadyRunning, Worker, hold_lock, run_forever

    config = _load(args, ("DISCORD_BOT_TOKEN", "ANTHROPIC_API_KEY"))
    if config is None:
        return 2
    data = Path(args.data)
    try:
        lock = hold_lock(data / "serve.lock")
    except AlreadyRunning:
        print("serve は、もう動いています（同じ data のフォルダで2つは動かせません）", file=sys.stderr)
        return 1

    def log(text: str) -> None:
        print(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S} {text}", flush=True)

    token = os.environ["DISCORD_BOT_TOKEN"]
    backup_key = os.environ.get(KEY_ENV)
    backup_dir = _backup_dir(config, data)
    private, shared = open_private(data / "private.db"), open_shared(data / "shared.db")
    desk = CommandDesk(config.guild_ids, data, log, keys=KeyDesk(config, data)) if config.slash_commands else None
    # 知らせ・コマンド・頼みごとは、すべてこの1つの discord.py のつなぎを通す（ADR 0046）。コマンドは、つなぐ前にサーバーごとに登録する（判断6）
    gateway = Gateway(token, log=log, intents=INTENTS, desk=desk, command_guild_ids=config.guild_ids)
    client = DiscordRequests(gateway)
    forget_log = open_forget_log(data / "api" / "forget.db")

    def forget_job() -> list:
        # API の「忘れるものの一覧」に写してから、サービスに伝えて待ち行列から消す（ADR 0026 判断3・0031）
        mirror_forgets(private, forget_log, datetime.now(timezone.utc))
        return deliver_forgets(private, config.services, run_service_command)

    def roster_job(excluded, now) -> None:
        log(record_roster(client, shared, config, excluded, now))

    worker = Worker(
        private, shared, config, data,
        run_cycle_job=lambda cfg, now, days: cycle_and_report(private, shared, cfg, client, now, days, quiet_when_idle=True, out=log),
        roster_job=roster_job,
        event_users=lambda event_id: client.list_event_users(config.guild_id, event_id),
        guild_event_users=client.list_event_users,
        log=log,
        backup_job=(lambda now: log(run_backup({"private.db": private, "shared.db": shared}, data, client,
                                               config.backup_channel_id, backup_key, now)))
        if config.backup_channel_id and backup_key else None,
        local_backup_job=(lambda now: log(run_local_backup({"private.db": private, "shared.db": shared}, data, backup_dir, backup_key, now)))
        if backup_dir and backup_key else None,
        forget_job=forget_job,
        service_job=lambda service: run_service(service, run_service_command),
        notify=lambda icon, text: tell_admins(client, config, icon, text, out=log),
        open_event_databases=lambda: (open_private(data / "private.db"), open_shared(data / "shared.db")),
    )
    if config.quick_channel_ids:
        quick_usage = Usage()
        worker.quick_job = QuickReader(private, shared, make_claude_llm(config.read_model, usage=quick_usage), config,
                                       worker.excluded, log=log, usage=quick_usage).run

    def start_gateway(on_dispatch, on_fatal) -> None:
        try:
            gateway.run_forever(on_dispatch)
        except FatalGateway as error:
            on_fatal(str(error))

    voices = sum(len(server.voice_channel_ids) for server in config.servers)
    log(f"serve を起動しました（毎時 {"・".join(str(m) for m in config.cycle_minutes)}分・サーバー {len(config.servers)}・記録するボイスチャンネル {voices}）")
    if (config.backup_channel_id or backup_dir) and not backup_key:
        log("バックアップの鍵（NEPLECTOR_BACKUP_KEY）が .env にありません。写しを取りません")
    try:
        return run_forever(worker, start_gateway, log=log)
    except KeyboardInterrupt:
        log("serve を止めました")
        return 0
    finally:
        lock.close()


def _backup_dir(config, data: Path) -> Path | None:
    """2か所目の写しを置くフォルダ（設定の backup_dir。data から見た場所か、/ から始まる場所）。無ければ None。"""
    return (data / config.backup_dir).resolve() if config.backup_dir else None


def cmd_backup(args: argparse.Namespace) -> int:
    """写しを今すぐ取って、設定にある置き場（backup_dir のフォルダ・バックアップのチャンネル）に置く
    （ADR 0021・0053。常駐の serve は、フォルダには毎時、チャンネルには毎日これを行う）。"""
    from .backup import KEY_ENV, BackupError, run_backup, run_local_backup
    from .bot import connected
    from .db import open_private, open_shared
    from .serve import INTENTS

    config = _load(args, ("DISCORD_BOT_TOKEN", KEY_ENV))
    if config is None:
        return 2
    data = Path(args.data)
    backup_dir = _backup_dir(config, data)
    if not config.backup_channel_id and not backup_dir:
        print("neplector.toml に backup_channel_id も backup_dir もありません", file=sys.stderr)
        return 2
    connections = {"private.db": open_private(data / "private.db"), "shared.db": open_shared(data / "shared.db")}
    status = 0
    if backup_dir:
        try:
            print(run_local_backup(connections, data, backup_dir, os.environ[KEY_ENV], datetime.now(timezone.utc)))
        except (BackupError, OSError) as error:   # フォルダに置けなくても、チャンネルには送る
            print(f"2か所目の写しを取れませんでした（{type(error).__name__}: {error}）", file=sys.stderr)
            status = 1
    if config.backup_channel_id:
        with connected(os.environ["DISCORD_BOT_TOKEN"], INTENTS) as client:
            print(run_backup(connections, data, client, config.backup_channel_id, os.environ[KEY_ENV], datetime.now(timezone.utc)))
    return status


def cmd_restore(args: argparse.Namespace) -> int:
    """写しを取り出し、空のフォルダに戻す（今の data は書き換えない）。--from があればそのフォルダの写しから、無ければバックアップのチャンネルから。"""
    from .backup import KEY_ENV, BackupError, restore, restore_local
    from .bot import connected
    from .serve import INTENTS

    if args.source:
        # フォルダから戻すのに要るのは鍵だけ。設定（neplector.toml）は写しの中にあるので、無くても戻せる
        from .env import load_env
        load_env(Path(args.data) / ".env")
        load_env(ROOT / ".env")
        if not os.environ.get(KEY_ENV):
            print(f"{KEY_ENV} が .env にありません", file=sys.stderr)
            return 2
        try:
            print(restore_local(Path(args.source), os.environ[KEY_ENV], Path(args.out), args.stamp))
        except BackupError as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    config = _load(args, ("DISCORD_BOT_TOKEN", KEY_ENV))
    if config is None:
        return 2
    if not config.backup_channel_id:
        print("neplector.toml に backup_channel_id がありません", file=sys.stderr)
        return 2
    try:
        with connected(os.environ["DISCORD_BOT_TOKEN"], INTENTS) as client:
            print(restore(client, config.backup_channel_id, os.environ[KEY_ENV], Path(args.out), args.stamp))
    except BackupError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def cmd_backfill(args: argparse.Namespace) -> int:
    """過去の取り込みを頼む（常駐の serve が、次の分に、この日からを取り込み直して読む）。"""
    from .config import ConfigError, load_config
    from .db import open_private
    from .private_state import set_state
    from .serve import BACKFILL_KEY, BACKFILL_NO_REREAD_KEY

    try:
        config = load_config(Path(args.data) / "neplector.toml")
        since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=config.tz)
    except (ConfigError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    private = open_private(Path(args.data) / "private.db")
    set_state(private, BACKFILL_NO_REREAD_KEY, "1" if args.no_reread else "")
    set_state(private, BACKFILL_KEY, since.isoformat())
    note = "読み直しはしません" if args.no_reread else "AI が読み直します（費用がかかります）"
    print(f"{args.since} からの取り込みを頼みました。{note}。動いている serve が、次の分に始めます（ログは data/logs/serve.log）")
    return 0


def cmd_webhook_authors(args: argparse.Namespace) -> int:
    """サービスの Webhook の過去の発言（名前に書いた人の ID が無い分）の、書いた人の一覧を取り込む（ADR 0061）。
    一覧は CSV（列 message_id・discord_user_id。ほかの列は見ない）。"""
    import csv

    from .db import open_private
    from .ledger import import_webhook_authors

    try:
        with open(args.file, encoding="utf-8-sig", newline="") as file:
            rows = [(str(row["message_id"]).strip(), str(row["discord_user_id"]).strip()) for row in csv.DictReader(file)]
        private = open_private(Path(args.data) / "private.db")
        try:
            count = import_webhook_authors(private, rows)
        finally:
            private.close()
    except (OSError, KeyError, ValueError) as error:
        print(f"取り込めませんでした：{error!r}", file=sys.stderr)
        return 2
    print(f"{count} 件を取り込みました。設定の service_webhook_ids にその Webhook があれば、次に取り込み直したとき"
          "（毎日の読み直しは7日前まで。急ぐなら backfill --since その日 --no-reread）に、書いた人の発言として記録します。一覧のファイルは消してかまいません")
    return 0


def cmd_backup_key(args: argparse.Namespace) -> int:
    """バックアップの鍵を作って .env に書く（表示はしない）。すでにあれば何もしない。"""
    from .backup import KEY_ENV, new_key

    env = ROOT / ".env"
    text = env.read_text(encoding="utf-8") if env.is_file() else ""
    if any(line.strip().startswith(f"{KEY_ENV}=") for line in text.splitlines()):
        print(f"{KEY_ENV} は、もう .env にあります（作り直すと、今までの写しが開けなくなります）")
        return 1
    with env.open("a", encoding="utf-8", newline="\n") as file:
        file.write(("" if text.endswith("\n") or not text else "\n") + f"{KEY_ENV}={new_key()}\n")
    print(f"{KEY_ENV} を .env に書きました。PC が壊れたときのために、.env を開いてこの値を PC の外にも保管してください")
    return 0


def cmd_api(args: argparse.Namespace) -> int:
    """データの API を動かす（ADR 0025・0026・0031）。同じ機械の中（127.0.0.1）からだけつながる。止めるときは Ctrl+C。"""
    from .api import HOST, Api, make_server
    from .config import ConfigError, load_config

    try:
        config = load_config(Path(args.data) / "neplector.toml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    server = make_server(Api(config, Path(args.data)), config.api.port)
    role = f"「{config.api.role}」のロールを持つ人" if config.api.role else "ロールが未設定のため、まだ誰も入れません"
    print(f"API を起動しました（http://{HOST}:{config.api.port}/v1/・{role}）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_admin(args: argparse.Namespace) -> int:
    """見張りの管理画面（ADR 0054）。引数なしで画面を動かす。passkey で、画面を開くパスキーを登録する住所を出す・並べる・消す。"""
    from .config import ConfigError, load_config
    from .passkey import create_enroll_token, enroll_path, load_passkeys, passkeys_path, remove_passkey

    data = Path(args.data)
    try:
        config = load_config(data / "neplector.toml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    settings = config.admin
    action = getattr(args, "passkey_action", None)
    if action is None:
        import threading
        from .admin import HOST, AdminApp, keep_history, make_server
        if not settings.tailscale_login or not settings.origin:
            print("neplector.toml の [admin] に tailscale_login と origin を書いてください（書くまで、画面は誰にも答えません）", file=sys.stderr)
        app = AdminApp(config, data)
        server = make_server(app, settings.port)
        stop = threading.Event()
        threading.Thread(target=keep_history, args=(app, stop), name="machine-history", daemon=True).start()   # 5分ごとに機械の様子を書く（ADR 0056）
        print(f"管理画面を起動しました（http://{HOST}:{settings.port}/。tailscale serve を通して開く）", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            server.server_close()
        return 0
    if action == "add":
        if not settings.origin:
            print("neplector.toml の [admin] に origin（tailscale serve の https の住所）を書いてください", file=sys.stderr)
            return 1
        token = create_enroll_token(enroll_path(data), datetime.now(timezone.utc))
        print("パスキーを登録する住所です。10分だけ・1回だけ使えます。登録する端末（Tailscale につないだもの）で開いてください：")
        print()
        print(f"{settings.origin}/enroll/{token}")
        return 0
    path = passkeys_path(data)
    try:
        if action == "list":
            passkeys = load_passkeys(path)
            if not passkeys:
                print("パスキーはありません")
            for item in passkeys:
                print(f"{item.credential_id[:12]}  {item.label}  登録 {item.created_at[:10]}")
            return 0
        removed = remove_passkey(path, args.id)
        print(f"パスキー「{removed.label}」を消しました。その端末では、もう開けません" if removed
              else f"先頭が {args.id} のパスキーが無いか、2つ以上あります（もっと長く書いてください）")
        return 0 if removed else 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2


def cmd_key(args: argparse.Namespace) -> int:
    """API のキーを作る・並べる・ラベルを変える・消す（ADR 0028）。`/neplector key` の画面ができるまで、機械の上で使う。"""
    from contextlib import closing

    from .api import holds_role, last_used, open_ro
    from .api_guard import load_stopped, stop_user, stopped_path, unstop_user
    from .api_keys import create_key, delete_key, keys_path, load_keys, relabel_key
    from .config import ConfigError, load_config

    data = Path(args.data)
    path = keys_path(data)
    try:
        config = load_config(data / "neplector.toml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        if args.action == "stop":
            stop_user(stopped_path(data), args.user, args.reason, datetime.now(timezone.utc))
            print(f"{args.user} を止めました。次の問い合わせから、その人のすべてのキーが使えません。戻すときは neplector key unstop --user {args.user}")
            return 0
        if args.action == "unstop":
            done = unstop_user(stopped_path(data), args.user)
            print(f"{args.user} を戻しました。次の問い合わせから使えます" if done else f"{args.user} は止まっていません")
            return 0 if done else 1
        if args.action == "stopped":
            stopped = load_stopped(stopped_path(data))
            if not stopped:
                print("止まっている人はいません")
            for user_id, item in sorted(stopped.items()):
                print(f"{user_id}  {item.get('at', '')[:19]}  {item.get('reason', '')}")
            return 0
        if args.action == "new":
            if not config.api.role:
                print("neplector.toml の [api] に role（API に入れるロールの名前）を書いてください", file=sys.stderr)
                return 1
            with closing(open_ro(data / "shared.db")) as shared:
                allowed = holds_role(shared, args.user, config.api.role)
            if not allowed:
                print(f"{args.user} は、今は「{config.api.role}」のロールを持っていません（ロールの記録は30分ごと）", file=sys.stderr)
                return 1
            key, record = create_key(path, args.user, args.label)
            print("キーを作りました。**このキーは二度と表示できません**。今コピーして、安全な所に保管してください：")
            print()
            print(key)
            print()
            print(f"見分けるための先頭：{record.prefix}　ラベル：{record.label}")
            return 0
        if args.action == "list":
            used = last_used(data / "logs" / "api-access.jsonl")
            keys = [k for k in load_keys(path) if args.user is None or k.user_id == args.user]
            if not keys:
                print("キーはありません")
            for k in keys:
                print(f"{k.prefix}  {k.user_id}  {k.label}  作った日 {k.created_at[:10]}  最後に使った日 {used.get(k.prefix, 'まだ')[:10]}")
            return 0
        if args.action == "label":
            record = relabel_key(path, args.prefix, args.label)
            print(f"ラベルを「{record.label}」にしました" if record else f"先頭が {args.prefix} のキーはありません")
            return 0 if record else 1
        record = delete_key(path, args.prefix)
        print(f"キー {record.prefix}（{record.label}）を消しました。次の問い合わせから使えません" if record else f"先頭が {args.prefix} のキーはありません")
        return 0 if record else 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neplector")
    parser.add_argument("--data", default=str(ROOT / "data"), help="設定とデータベースを置くフォルダ（既定：プロジェクトの data/）")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="常駐して、知らせの記録と30分ごとの処理を行う").set_defaults(func=cmd_serve)
    commands.add_parser("cycle", help="1回の処理（取り込み → 読み取り → 共有の更新）を今すぐ行う").set_defaults(func=cmd_cycle)
    commands.add_parser("members", help="サーバーのメンバー・ロール・イベントを名簿に記録する").set_defaults(func=cmd_members)
    commands.add_parser("backup", help="写しを今すぐ取って、設定にある置き場（フォルダ・バックアップのチャンネル）に置く").set_defaults(func=cmd_backup)
    restore_parser = commands.add_parser("restore", help="写しを取り出し、空のフォルダに戻す（バックアップのチャンネルか、--from のフォルダから）")
    restore_parser.add_argument("--out", required=True, help="戻す先（空のフォルダ。今の data は書き換えない）")
    restore_parser.add_argument("--from", dest="source", help="写しのあるフォルダ（2か所目の写し。無ければ、バックアップのチャンネルから取る）")
    restore_parser.add_argument("--stamp", help="戻す写しの日時（例 20261103T194000Z。無ければ、いちばん新しいもの）")
    restore_parser.set_defaults(func=cmd_restore)
    backfill_parser = commands.add_parser("backfill", help="過去の取り込みを頼む（動いている serve が、次の分に行う）")
    backfill_parser.add_argument("--since", required=True, help="取り込み直す最初の日（コミュニティの時刻。例 2026-03-01）")
    backfill_parser.add_argument("--no-reread", action="store_true", help="取り込み直すだけで、AI は読み直さない（新しい列を埋めるとき。ADR 0039）")
    backfill_parser.set_defaults(func=cmd_backfill)
    webhook_authors_parser = commands.add_parser("webhook-authors", help="サービスの Webhook の過去の発言の、書いた人の一覧（CSV）を取り込む（ADR 0061）")
    webhook_authors_parser.add_argument("file", help="CSV（列 message_id・discord_user_id）")
    webhook_authors_parser.set_defaults(func=cmd_webhook_authors)
    commands.add_parser("backup-key", help="バックアップの鍵を作って .env に書く（表示しない）").set_defaults(func=cmd_backup_key)
    commands.add_parser("api", help="データの API を動かす（同じ機械の中からだけつながる）").set_defaults(func=cmd_api)
    key_parser = commands.add_parser("key", help="API のキーを作る・並べる・ラベルを変える・消す")
    key_actions = key_parser.add_subparsers(dest="action", required=True)
    key_stop = key_actions.add_parser("stop", help="その人のすべてのキーを止める（消さずに。ADR 0041）")
    key_stop.add_argument("--user", required=True, help="止める人の Discord のユーザー ID")
    key_stop.add_argument("--reason", default="運営者が止めました", help="理由（自分のメモ）")
    key_unstop = key_actions.add_parser("unstop", help="止めた人を戻す")
    key_unstop.add_argument("--user", required=True, help="戻す人の Discord のユーザー ID")
    key_actions.add_parser("stopped", help="止めた人を並べる")
    key_new = key_actions.add_parser("new", help="キーを作る（1回だけ表示する）")
    key_new.add_argument("--user", required=True, help="持ち主の Discord のユーザー ID（設定の api.role のロールを持つ人）")
    key_new.add_argument("--label", required=True, help="何のためのキーか（例：Neptopia 本番）")
    key_list = key_actions.add_parser("list", help="キーを並べる")
    key_list.add_argument("--user", help="この人のキーだけ")
    key_label = key_actions.add_parser("label", help="ラベルを変える")
    key_label.add_argument("prefix", help="キーの先頭7文字（npk_ の後ろ）")
    key_label.add_argument("label")
    key_delete = key_actions.add_parser("delete", help="キーを消す（次の問い合わせから使えない）")
    key_delete.add_argument("prefix", help="キーの先頭7文字（npk_ の後ろ）")
    key_parser.set_defaults(func=cmd_key)
    admin_parser = commands.add_parser("admin", help="見張りの管理画面を動かす（機械の中で待ち、tailscale serve で出す）。passkey でパスキーを扱う")
    admin_actions = admin_parser.add_subparsers(dest="admin_action")
    passkey_parser = admin_actions.add_parser("passkey", help="管理画面を開くパスキー")
    passkey_actions = passkey_parser.add_subparsers(dest="passkey_action", required=True)
    passkey_actions.add_parser("add", help="パスキーを登録する住所を出す（10分・1回きり）")
    passkey_actions.add_parser("list", help="登録したパスキーを並べる")
    passkey_remove = passkey_actions.add_parser("remove", help="パスキーを消す（携帯を無くしたときなど）")
    passkey_remove.add_argument("id", help="list で出る ID の先頭（8文字以上）")
    admin_parser.set_defaults(func=cmd_admin)
    args = parser.parse_args(argv)
    return args.func(args)
