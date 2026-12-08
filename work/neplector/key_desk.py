"""`/neplector key` の画面（ADR 0028 判断4・0043・0047）。キーを作る・確かめる・名前を変える・消すのを、本人にだけ見えるメッセージで行う。

- 使えるのは、設定の api.role のロールを今持っている人だけ（ADR 0032）。ボタンを押すたびに確かめる（古い画面のボタンを後から押した場合のため）
- 外から使えるようになる（設定の api.public_url を書く）までは「準備中」と答える。運営者（admin_ids）だけは、試せるように画面が出る
- 消す・名前を変えるのは、自分のキーだけ
- キーそのものは、作った直後の画面に1回だけ出す。残さない。ログにも書かない

見た目は Discord の新しい画面部品（Components V2）を、discord.py の部品で作る：色の付いた枠（Container）の中に、文（TextDisplay）・
区画（Section）・区切り線（Separator）・ボタンの行（ActionRow）を並べる。この形では、投稿の本文（content）は使えない。
一度この形にした画面は前の形に戻せないので、失敗の知らせなども同じ形で出す（notice）。

ボタンは DynamicItem（KeyButton）：custom_id の形（`nkey:show:…` など）から、discord.py が押されたボタンを作り直して callback を呼ぶ。
画面を覚えておかなくてよいので、serve を再起動したあとも押せる。押されたときの処理は、コマンドの係（client.desk。command_desk.CommandDesk）に渡す。
KeyDesk のメソッドは DB・ファイルを読み書きするので、コマンド専用のスレッドで呼ばれる（discord.py の画面部品は、流れの外でも作れる）。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import discord

from .api import holds_role, last_used
from .api_guard import load_stopped, stopped_path
from .api_keys import LABEL_LIMIT, ApiKey, create_key, delete_key, keys_path, load_keys, relabel_key
from .config import Config

PREFIX = "nkey:"
PAGE_SIZE = 5         # 1ページのキーの数。1つの画面の部品は40個まで（キー1本で3個使う）
MODAL_SECONDS = 15 * 60   # 入力欄を開いてから、discord.py が覚えておく長さ
OPENS_MODAL = ("new", "label")   # 押すと入力欄を開くボタン
BLUE, GREEN, RED, YELLOW, GREY = 0x5865F2, 0x57F287, 0xED4245, 0xFEE75C, 0x99AAB5   # 枠の色（Discord の色に合わせる）
SECONDARY, PRIMARY, DANGER = discord.ButtonStyle.secondary, discord.ButtonStyle.primary, discord.ButtonStyle.danger

NOT_ALLOWED = "`/neplector key` を使えるのは、「{role}」のロールを持っている人だけです。"
PREPARING = ("## 🚧 API はまだ準備中です\n外から使えるようになったら、ここで自分のキーを作れます。\n"
             "このコマンドが、そのときに使い方を案内します。もう一度お知らせはしません。")
GONE = "そのキーはもうありません。"
STOPPED = "⛔ API の利用が止められています。運営者に聞いてください。新しいキーは作れません（今あるキーは見る・消すことができます）。"


class KeyButton(discord.ui.DynamicItem[discord.ui.Button],
                template=r"nkey:(?P<action>home|show|delete|confirm|new|label)(?::(?P<argument>[^:]*))?"):
    """キーの画面のボタン。custom_id は `nkey:動き:引数`（引数はページの番号か、キーの先頭）。"""

    def __init__(self, action: str, argument: str = "", label: str | None = None, style: discord.ButtonStyle = SECONDARY,
                 disabled: bool = False) -> None:
        custom_id = f"{PREFIX}{action}:{argument}" if argument else f"{PREFIX}{action}"
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=custom_id, disabled=disabled))
        self.action, self.argument = action, argument

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match) -> "KeyButton":
        return cls(match["action"], match["argument"] or "", item.label, item.style, item.disabled)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.desk.press(interaction, self.action, self.argument)


class LabelModal(discord.ui.Modal):
    """キーの名前の入力欄。入力欄は Label で包む（ADR 0043）。custom_id は discord.py が人ごとに別のものを付ける。"""

    def __init__(self, action: str, argument: str, title: str, current: str = "") -> None:
        super().__init__(title=title, timeout=MODAL_SECONDS)
        self.action, self.argument = action, argument
        self.name = discord.ui.TextInput(custom_id="label", style=discord.TextStyle.short, min_length=1, max_length=LABEL_LIMIT,
                                         required=True, default=current or None)
        self.add_item(discord.ui.Label(text="名前", description="何のためのキーか（例：同期サービス）", component=self.name))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.client.desk.submit(interaction, self.action, self.argument, self.name.value)


def _text(content: str) -> discord.ui.TextDisplay:
    return discord.ui.TextDisplay(content)


def _line() -> discord.ui.Separator:
    return discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)


def _section(content: str, accessory: discord.ui.Item) -> discord.ui.Section:
    """左に文、右にボタン。"""
    return discord.ui.Section(_text(content), accessory=accessory)


def _screen(color: int, *items: discord.ui.Item | None) -> discord.ui.LayoutView:
    """色の付いた枠1つの画面。None は飛ばす。"""
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*(item for item in items if item is not None), accent_colour=color))
    return view


def notice(text: str, color: int = GREY) -> discord.ui.LayoutView:
    """文だけの画面（使えない・準備中・失敗など）。"""
    return _screen(color, _text(text))


class KeyDesk:
    def __init__(self, config: Config, data: Path) -> None:
        self.config, self.data = config, Path(data)

    @property
    def path(self) -> Path:
        return keys_path(self.data)

    def _own(self, user_id: str) -> list[ApiKey]:
        return [key for key in load_keys(self.path) if key.user_id == user_id]

    def _is_stopped(self, user_id: str) -> bool:
        return user_id in load_stopped(stopped_path(self.data))

    def _refusal(self, user_id: str, shared: sqlite3.Connection) -> discord.ui.LayoutView | None:
        """使えない人・準備中なら、その知らせ。使えるなら None。"""
        role = self.config.api.role
        if not user_id or not role or not holds_role(shared, user_id, role):
            return notice(NOT_ALLOWED.format(role=role or "（未設定）"))
        if not self.config.api.public_url and user_id not in self.config.admin_ids:
            return notice(PREPARING, YELLOW)
        return None

    # ---- 入口（コマンド専用のスレッドで呼ばれる） ----

    def open(self, user_id: str, shared: sqlite3.Connection) -> discord.ui.LayoutView:
        """`/neplector key` を打った。"""
        return self._refusal(user_id, shared) or self._home(user_id)

    def modal(self, user_id: str, action: str, argument: str) -> LabelModal:
        """入力欄を開くボタン（OPENS_MODAL）が押された。持ち主かは、入力のあとの submit で確かめる。人のキーの名前は入れない。"""
        if action == "label":
            current = next((key.label for key in self._own(user_id) if key.prefix == argument), "")
            return LabelModal("label", argument, "名前を変える", current)
        return LabelModal("new", "", "新しいキー")

    def press(self, user_id: str, action: str, argument: str, shared: sqlite3.Connection) -> discord.ui.LayoutView:
        """画面のボタン（入力欄を開くもの以外）が押された。次の画面を返す。"""
        refusal = self._refusal(user_id, shared)
        if refusal is not None:
            return refusal
        if action == "show":
            return self._detail(user_id, argument)
        if action == "delete":
            return self._confirm(user_id, argument)
        if action == "confirm":
            removed = delete_key(self.path, argument, user_id)
            return self._home(user_id, note=f"🗑️ 「{removed.label}」を消しました。次の問い合わせから使えません。" if removed else GONE)
        return self._home(user_id, int(argument or 0) if action == "home" else 0)

    def submit(self, user_id: str, action: str, argument: str, label: str, shared: sqlite3.Connection,
               now: datetime) -> discord.ui.LayoutView:
        """入力欄の名前が送られた。"""
        refusal = self._refusal(user_id, shared)
        if refusal is not None:
            return refusal
        if action == "new":
            if self._is_stopped(user_id):   # 押されても作らない（ADR 0054 判断6）
                return self._home(user_id)
            return self._create(user_id, label, now)
        try:
            changed = relabel_key(self.path, argument, label, user_id)
        except ValueError as error:
            return self._home(user_id, note=f"⚠️ {error}")
        return self._home(user_id, note=f"✏️ 名前を「{changed.label}」に変えました。" if changed else GONE)

    # ---- 画面 ----

    def _preparing_note(self) -> discord.ui.TextDisplay | None:
        if self.config.api.public_url:
            return None
        return _text("-# 🚧 **準備中**：外からはまだ使えません。この画面は運営者にだけ見えています。")

    def _usage(self) -> discord.ui.TextDisplay | None:
        api = self.config.api
        parts = []
        if api.public_url:
            parts.append(f"-# 住所　`{api.public_url}`")
        docs = api.docs_url or (f"{api.public_url}/docs" if api.public_url else "")
        if docs:
            parts.append(f"-# 使い方　{docs}")
        return _text("\n".join(parts)) if parts else None

    def _home(self, user_id: str, page: int = 0, note: str = "") -> discord.ui.LayoutView:
        keys = self._own(user_id)
        used = last_used(self.data / "logs" / "api-access.jsonl")
        pages = max(1, (len(keys) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        shown = keys[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        listed = []
        for key in shown:
            last = used.get(key.prefix)
            listed.append(_section(f"**{key.label}**\n-# `{key.prefix}…`・作成 {key.created_at[:10]}・最後に使った日 {last[:10] if last else 'まだ'}",
                                   KeyButton("show", key.prefix, "管理")))
        if not keys:
            listed.append(_text("まだありません。サービスごとに分けて作ると、漏れたときにそのキーだけ消せます。"))
        stopped = self._is_stopped(user_id)
        buttons = [] if stopped else [KeyButton("new", label="＋ 新しいキー", style=PRIMARY)]
        if stopped:   # 理由は運営者が自分用に書いたメモなので出さない
            note = f"{STOPPED}\n{note}" if note else STOPPED
        if pages > 1:
            buttons += [KeyButton("home", str(page - 1), "◀ 前へ", disabled=page == 0),
                        KeyButton("home", str(page + 1), "次へ ▶", disabled=page >= pages - 1)]
        count = f"{len(keys)}本" + (f"・{page + 1} / {pages} ページ" if pages > 1 else "")
        return _screen(BLUE, _text(f"## 🔑 あなたの API キー\n-# {count}"), _text(note) if note else None, _line(),
                       *listed, _line(), discord.ui.ActionRow(*buttons) if buttons else None, self._usage(), self._preparing_note())

    def _detail(self, user_id: str, prefix: str) -> discord.ui.LayoutView:
        key = next((item for item in self._own(user_id) if item.prefix == prefix), None)
        if key is None:
            return self._home(user_id, note=GONE)
        last = last_used(self.data / "logs" / "api-access.jsonl").get(key.prefix)
        facts = f"先頭　`{key.prefix}…`\n作成　{key.created_at[:10]}\n最後に使った日　{last[:10] if last else 'まだ'}"
        return _screen(BLUE, _text(f"## 🔑 {key.label}"), _text(facts), _line(),
                       discord.ui.ActionRow(KeyButton("label", key.prefix, "✏️ 名前を変える"), KeyButton("delete", key.prefix, "🗑️ 消す", DANGER),
                                            KeyButton("home", "0", "← 戻る")))

    def _confirm(self, user_id: str, prefix: str) -> discord.ui.LayoutView:
        key = next((item for item in self._own(user_id) if item.prefix == prefix), None)
        if key is None:
            return self._home(user_id, note=GONE)
        return _screen(RED, _text(f"## ⚠️ 「{key.label}」を消しますか？"),
                       _text("すぐ使えなくなり、元に戻せません。このキーを使っているサービスは止まります。"), _line(),
                       discord.ui.ActionRow(KeyButton("confirm", key.prefix, "🗑️ 消す", DANGER), KeyButton("show", key.prefix, "やめる")))

    def _create(self, user_id: str, label: str, now: datetime) -> discord.ui.LayoutView:
        try:
            key, record = create_key(self.path, user_id, label, now)
        except ValueError as error:
            return self._home(user_id, note=f"⚠️ {error}")
        warning = ("**これが表示されるのは今だけです。** すぐ控えてください。\n"
                   "パスワードと同じです。人に渡さず、GitHub などに上げないでください。漏れたら、この画面で消してください。")
        return _screen(GREEN, _text(f"## ✅ 「{record.label}」を作りました"), _text(f"```\n{key}\n```"), _text(warning), self._usage(), _line(),
                       discord.ui.ActionRow(KeyButton("home", "0", "控えました（画面を閉じる）", PRIMARY)))
