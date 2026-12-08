"""`/neplector key` の画面（ADR 0028 判断4・0043・0047）。架空のデータだけを使う。

画面は discord.py の部品（LayoutView）なので、Discord に送る形（to_components）に戻して確かめる。discord.py が入っている環境で動く。
受け口（ボタン・入力欄が押されたときの流れ）は test_command_desk.py。
"""

import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import discord

from neplector.api_guard import stop_user, stopped_path, unstop_user
from neplector.api_keys import create_key, find_key, keys_path, load_keys
from neplector.config import ApiSettings, Config, ConfigError, load_config
from neplector.db import open_shared
from neplector.key_desk import PAGE_SIZE, KeyButton, KeyDesk, LabelModal

GUILD = "900"
NOW = datetime(2026, 11, 10, 3, 0, tzinfo=timezone.utc)
URL = "https://api.example.com"


def slash(user="u1"):
    """`/neplector key` を打つ。"""
    return lambda desk, shared: desk.open(user, shared)


def button(custom_id, user="u1"):
    """画面のボタンを押す（custom_id は画面にあるもの）。"""
    action, _, argument = custom_id[len("nkey:"):].partition(":")
    return lambda desk, shared: desk.press(user, action, argument, shared)


def modal(action, value, argument="", user="u1"):
    """入力欄に名前を入れて送る。"""
    return lambda desk, shared: desk.submit(user, action, argument, value, shared, NOW)


def parts_of(screen):
    """画面の部品を、枠・区画・行の中まで全部たどる（Discord に送る形）。"""
    stack, found = list(screen.to_components()), []
    while stack:
        item = stack.pop(0)
        found.append(item)
        stack[:0] = list(item.get("components") or []) + ([item["accessory"]] if item.get("accessory") else [])
    return found


def ids_of(screen):
    """押せる部品（ボタン）の custom_id。"""
    return [item["custom_id"] for item in parts_of(screen) if "custom_id" in item]


def text_of(screen):
    """画面の文を全部つなげたもの。"""
    return "\n".join(item["content"] for item in parts_of(screen) if item.get("type") == 10)


def dump(screen):
    return json.dumps(screen.to_components(), ensure_ascii=False)


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.shared = open_shared(self.data / "shared.db")
        self.addCleanup(self.shared.close)
        with self.shared:
            self.shared.execute("INSERT INTO roles (role_id, name, position, active) VALUES ('r1', 'member', 1, 1)")
            for user in ("u1", "u2", "boss"):
                self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-01T00:00:00+00:00', ?, 'r1')", (user,))

    def desk(self, public=True, docs=""):
        settings = ApiSettings(role="member", public_url=URL if public else "", docs_url=docs)
        return KeyDesk(Config(guild_id=GUILD, channel_ids=("2",), api=settings, admin_ids=("boss",)), self.data)

    def do(self, action, desk=None):
        return action(desk or self.desk(), self.shared)

    def keys(self):
        return load_keys(keys_path(self.data))


class AccessTests(Base):
    def test_only_the_role_can_use_it(self):
        screen = self.do(slash("stranger"))
        self.assertIn("member", text_of(screen))
        self.assertEqual(ids_of(screen), [])

    def test_a_stale_button_is_checked_again(self):                        # ロールを外されたあとに、古い画面で押す
        self.do(modal("new", "架空"))
        with self.shared:
            self.shared.execute("DELETE FROM role_snapshots WHERE user_id = 'u1'")
            self.shared.execute("INSERT INTO role_snapshots VALUES ('2026-11-02T00:00:00+00:00', 'u2', 'r1')")
        before = len(self.keys())
        self.assertEqual(ids_of(self.do(modal("new", "もう1本"))), [])
        self.assertEqual(ids_of(self.do(button(f"nkey:confirm:{self.keys()[0].prefix}"))), [])
        self.assertEqual(len(self.keys()), before)

    def test_before_going_public_it_says_preparing_and_makes_nothing(self):
        desk = self.desk(public=False)
        screen = self.do(slash(), desk)
        self.assertIn("準備中", text_of(screen))
        self.assertEqual(ids_of(screen), [])
        self.do(modal("new", "架空"), desk)
        self.assertEqual(self.keys(), [])

    def test_the_operator_can_try_it_before_going_public(self):
        desk = self.desk(public=False)
        screen = self.do(slash("boss"), desk)
        self.assertIn("nkey:new", ids_of(screen))
        self.assertIn("準備中", text_of(screen))

    def test_someone_without_the_role_gets_no_screen_even_as_operator(self):
        with self.shared:
            self.shared.execute("DELETE FROM role_snapshots WHERE user_id = 'boss'")
        self.assertEqual(ids_of(self.do(slash("boss"), self.desk(public=False))), [])


class CreateTests(Base):
    def test_the_button_opens_an_input(self):
        form = self.desk().modal("u1", "new", "")
        self.assertIsInstance(form, LabelModal)
        self.assertEqual((form.action, form.argument), ("new", ""))
        label = form.to_dict()["components"][0]
        self.assertEqual(label["type"], 18)                                 # Discord の今の形（Label で包む）
        self.assertEqual(label["component"]["type"], 4)

    def test_each_input_has_its_own_id(self):                              # 2人が同時に開いても、取り違えない
        self.assertNotEqual(self.desk().modal("u1", "new", "").custom_id, self.desk().modal("u2", "new", "").custom_id)

    def test_the_key_is_shown_once_and_works(self):
        screen = self.do(modal("new", "同期サービス"))
        key = text_of(screen).split("```")[1].strip()
        self.assertTrue(key.startswith("npk_"))
        record = find_key(self.keys(), key)
        self.assertEqual((record.user_id, record.label), ("u1", "同期サービス"))
        self.assertIn("今だけ", text_of(screen))
        self.assertNotIn(key, (keys_path(self.data)).read_text(encoding="utf-8"))   # キーそのものは残さない
        home = self.do(button("nkey:home:0"))
        self.assertNotIn(key, dump(home))

    def test_the_address_is_shown_when_there_is_one(self):
        screen = self.do(modal("new", "架空"), self.desk(docs="https://docs.example.com"))
        self.assertIn(URL, text_of(screen))
        self.assertIn("https://docs.example.com", text_of(screen))

    def test_a_bad_label_makes_no_key(self):
        screen = self.do(modal("new", "   "))
        self.assertIn("⚠️", text_of(screen))
        self.assertEqual(self.keys(), [])


class StoppedTests(Base):
    """止められた人（ADR 0054 判断6）。"""

    def stop(self, user="u1", reason="架空の理由メモ"):
        stop_user(stopped_path(self.data), user, reason, NOW)

    def test_a_stopped_person_is_told_and_gets_no_new_key_button(self):
        create_key(keys_path(self.data), "u1", "架空", NOW)
        self.stop()
        screen = self.do(slash())
        self.assertIn("止められています", text_of(screen))
        self.assertNotIn("架空の理由メモ", text_of(screen))              # 運営者の自分用のメモは見せない
        self.assertNotIn("nkey:new", ids_of(screen))
        self.assertTrue(any(i.startswith("nkey:show:") for i in ids_of(screen)))   # 今あるキーは見られる

    def test_a_stopped_person_cannot_make_a_key_even_with_an_old_screen(self):
        self.stop()
        screen = self.do(modal("new", "新しいの"))
        self.assertEqual(self.keys(), [])
        self.assertIn("止められています", text_of(screen))

    def test_a_stopped_person_can_still_delete_a_leaked_key(self):
        record = create_key(keys_path(self.data), "u1", "架空", NOW)[1]
        self.stop()
        self.do(button(f"nkey:confirm:{record.prefix}"))
        self.assertEqual(self.keys(), [])

    def test_other_people_are_not_affected(self):
        self.stop("u2")
        self.assertIn("nkey:new", ids_of(self.do(slash("u1"))))

    def test_after_unstopping_the_button_is_back(self):
        self.stop()
        unstop_user(stopped_path(self.data), "u1")
        self.assertIn("nkey:new", ids_of(self.do(slash())))


class ManageTests(Base):
    def seed(self, user="u1", label="架空"):
        return create_key(keys_path(self.data), user, label, NOW)[1]

    def test_the_list_shows_only_your_keys(self):
        self.seed("u1", "自分の")
        other = self.seed("u2", "ほかの人の")
        screen = self.do(slash())
        self.assertIn("自分の", text_of(screen))
        self.assertNotIn("ほかの人の", dump(screen))
        self.assertNotIn(other.prefix, dump(screen))

    def test_deleting_asks_first(self):
        key = self.seed()
        self.assertIn(f"nkey:show:{key.prefix}", ids_of(self.do(slash())))   # 一覧の「管理」
        screen = self.do(button(f"nkey:show:{key.prefix}"))
        self.assertIn(f"nkey:delete:{key.prefix}", ids_of(screen))
        screen = self.do(button(f"nkey:delete:{key.prefix}"))
        self.assertIn("消しますか", text_of(screen))
        self.assertIn(f"nkey:show:{key.prefix}", ids_of(screen))                # やめる：詳しくに戻る
        self.assertEqual(len(self.keys()), 1)
        screen = self.do(button(f"nkey:confirm:{key.prefix}"))
        self.assertEqual(self.keys(), [])
        self.assertIn("消しました", text_of(screen))

    def test_you_cannot_touch_someone_elses_key(self):                    # 人の画面の ID を送っても効かない
        other = self.seed("u2")
        self.assertIn("ありません", text_of(self.do(button(f"nkey:confirm:{other.prefix}"))))
        self.assertIn("ありません", text_of(self.do(button(f"nkey:show:{other.prefix}"))))
        self.assertIn("ありません", text_of(self.do(modal("label", "乗っ取り", other.prefix))))
        self.assertEqual(self.keys()[0].label, "架空")
        self.assertEqual(len(self.keys()), 1)

    def test_renaming(self):
        key = self.seed()
        form = self.desk().modal("u1", "label", key.prefix)
        self.assertEqual(form.to_dict()["components"][0]["component"]["value"], "架空")
        self.do(modal("label", "新しい名前", key.prefix))
        self.assertEqual(self.keys()[0].label, "新しい名前")

    def test_the_input_does_not_show_someone_elses_label(self):
        other = self.seed("u2", "秘密の名前")
        form = self.desk().modal("u1", "label", other.prefix)
        self.assertNotIn("秘密の名前", json.dumps(form.to_dict(), ensure_ascii=False))

    def test_many_keys_are_split_into_pages(self):
        for n in range(PAGE_SIZE + 2):
            self.seed(label=f"キー{n}")
        first = self.do(slash())
        self.assertEqual(len([i for i in ids_of(first) if i.startswith("nkey:show:")]), PAGE_SIZE)
        self.assertIn("nkey:home:1", ids_of(first))
        second = self.do(button("nkey:home:1"))
        self.assertEqual(len([i for i in ids_of(second) if i.startswith("nkey:show:")]), 2)
        self.assertIn("2 / 2 ページ", text_of(second))

    def test_discord_limits_are_kept(self):
        for n in range(PAGE_SIZE + 1):
            self.seed(label="あ" * 50)
        for screen in (self.do(slash(), self.desk(docs="https://docs.example.com")), self.do(modal("new", "い" * 50))):
            self.assertIsInstance(screen, discord.ui.LayoutView)               # 新しい画面部品。本文は使わない
            self.assertLessEqual(len(parts_of(screen)), 40)                     # 1つの画面の部品は40個まで
            self.assertLessEqual(len(text_of(screen)), 4000)                    # 文は合わせて4000文字まで
            for item in parts_of(screen):
                if item["type"] == 1:
                    self.assertLessEqual(len(item["components"]), 5)
                if "custom_id" in item:
                    self.assertLessEqual(len(item["custom_id"]), 100)
                if item["type"] == 2:
                    self.assertLessEqual(len(item["label"]), 80)


class ButtonTests(Base):
    """ボタンは、custom_id から discord.py が作り直す（DynamicItem）。画面に出るボタンは、どれも作り直せる。"""

    def test_every_button_on_the_screens_can_be_rebuilt(self):
        key = create_key(keys_path(self.data), "u1", "架空", NOW)[1]
        screens = [self.do(slash()), self.do(button(f"nkey:show:{key.prefix}")), self.do(button(f"nkey:delete:{key.prefix}")),
                   self.do(modal("new", "もう1本"))]
        pattern = KeyButton.__discord_ui_compiled_template__
        for custom_id in [custom_id for screen in screens for custom_id in ids_of(screen)]:
            match = pattern.fullmatch(custom_id)
            self.assertIsNotNone(match, custom_id)
            rebuilt = KeyButton(match["action"], match["argument"] or "")
            self.assertEqual(rebuilt.item.custom_id, custom_id)

    def test_other_ids_are_not_ours(self):
        pattern = KeyButton.__discord_ui_compiled_template__
        for custom_id in ("someone_else:1", "nkey:pick:0", "nkey:", "nkey:show:a:b"):
            self.assertIsNone(pattern.fullmatch(custom_id), custom_id)
        self.assertIsInstance(pattern, re.Pattern)


class ConfigTests(unittest.TestCase):
    def load(self, text):
        path = Path(tempfile.mkdtemp()) / "neplector.toml"
        path.write_text('guild_id = "1"\nchannel_ids = ["2"]\n[api]\n' + text, encoding="utf-8")
        return load_config(path)

    def test_values(self):
        api = self.load('public_url = "https://api.example.com/"\ndocs_url = "https://docs.example.com"\n').api
        self.assertEqual((api.public_url, api.docs_url), ("https://api.example.com", "https://docs.example.com"))

    def test_only_https(self):
        with self.assertRaises(ConfigError):
            self.load('public_url = "http://api.example.com"\n')


if __name__ == "__main__":
    unittest.main()
