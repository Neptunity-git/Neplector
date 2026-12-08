"""見張りの管理画面（ADR 0054）。架空の端末（test_passkey の Device）と架空のデータだけを使う。"""

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from neplector.admin import COOKIE, AdminApp, keep_history, make_server
from neplector.machine_history import history_path
from neplector.api_guard import alerts_path, load_stopped, stop_user, stopped_path
from neplector.api_keys import create_key, keys_path, load_keys
from neplector.config import AdminSettings, ApiSettings, Config
from neplector.db import open_shared
from neplector.machine_status import Battery, Disk, Machine
from neplector.passkey import b64url, create_enroll_token, enroll_path, load_passkeys, passkeys_path
from tests.test_passkey import ORIGIN, RP_ID, Device

LOGIN = "owner@example.com"
NOW = datetime(2026, 11, 17, 3, 0, tzinfo=timezone.utc)
MACHINE = Machine(load=(0.1, 0.2, 0.3), cpus=4, memory_total=8 << 30, memory_available=6 << 30, uptime_seconds=90000,
                  batteries=[Battery("BAT0", 80, "Not charging", 91.5, 120)], on_mains=True, temperatures=[("acpitz", 41.0)],
                  disks=[Disk("/", 200 << 30, 50 << 30, 150 << 30)])


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        shared = open_shared(self.data / "shared.db")
        with shared:
            shared.execute("INSERT INTO members (user_id, display_name, is_bot) VALUES ('100', '架空のアリス', 0)")
        shared.close()
        self.app = self.make_app()
        self.device = Device()

    def make_app(self, login=LOGIN, origin=ORIGIN):
        config = Config(guild_id="1", channel_ids=("2",), api=ApiSettings(role="member"),
                        admin=AdminSettings(tailscale_login=login, origin=origin, services=("neplector", "neplector-api")))
        return AdminApp(config, self.data, machine=lambda: MACHINE,
                        services=lambda names: {name: "active" if name == "neplector" else "failed" for name in names})

    def request(self, method, path, body=b"", cookie=None, now=NOW, login=LOGIN, origin=ORIGIN, app=None):
        headers = {"Tailscale-User-Login": login} if login else {}
        if origin and method == "POST":
            headers["Origin"] = origin
        if cookie:
            headers["Cookie"] = f"other=1; {COOKIE}={cookie}"
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        return (app or self.app).handle(method, path, headers, body, now)

    def json_of(self, response):
        return json.loads(response.body)

    def enroll(self, device=None, label="携帯"):
        device = device or self.device
        token = create_enroll_token(enroll_path(self.data), NOW)
        options = self.json_of(self.request("POST", f"/enroll/{token}/options"))
        client, attestation = device.create(self.decode(options["challenge"]))
        return token, self.request("POST", f"/enroll/{token}", {"clientDataJSON": b64url(client), "attestationObject": b64url(attestation), "label": label})

    @staticmethod
    def decode(text):
        from neplector.passkey import from_b64url
        return from_b64url(text)

    def assertion(self, options_path, extra=None, device=None, cookie=None, now=NOW):
        device = device or self.device
        options = self.json_of(self.request("POST", options_path, {**(extra or {})}, cookie=cookie, now=now))
        client, auth, signature = device.sign(self.decode(options["challenge"]))
        return {"id": b64url(device.credential_id), "clientDataJSON": b64url(client), "authenticatorData": b64url(auth),
                "signature": b64url(signature), **(extra or {})}

    def login(self, now=NOW):
        response = self.request("POST", "/login", self.assertion("/login/options", now=now), now=now)
        self.assertEqual(response.status, 200, response.body)
        cookie = dict(response.headers)["Set-Cookie"]
        return cookie.split(";")[0].split("=", 1)[1]

    def csrf_of(self, page):
        text = page.body.decode()
        return text.split("data-csrf='")[1].split("'")[0] if "data-csrf='" in text else text.split("name='csrf' value='")[1].split("'")[0]


class GateTests(Base):
    def test_only_the_owners_tailscale_account_gets_any_answer(self):
        for login in (None, "someone@example.com", LOGIN + " "):
            for method, path in (("GET", "/"), ("POST", "/login/options"), ("GET", "/enroll/x"), ("POST", "/stop")):
                with self.subTest(login=login, path=path):
                    self.assertEqual(self.request(method, path, login=login).status, 403)
        self.assertEqual(self.request("GET", "/").status, 200)

    def test_without_settings_nobody_gets_in(self):
        for app in (self.make_app(login=""), self.make_app(origin="")):
            self.assertEqual(self.request("GET", "/", login=LOGIN, app=app).status, 403)

    def test_posts_from_another_page_are_refused(self):   # ほかのページに、ボタンを押させない
        for origin in (None, "https://evil.example", "null"):
            self.assertEqual(self.request("POST", "/login/options", origin=origin).status, 403)

    def test_pages_forbid_outside_parts_and_framing(self):
        response = self.request("GET", "/")
        policy = dict(response.headers)["Content-Security-Policy"]
        self.assertIn("default-src 'none'", policy)
        self.assertIn("frame-ancestors 'none'", policy)

    def test_the_server_waits_on_this_machine_only(self):
        server = make_server(self.app, 0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")


class EnrollTests(Base):
    def test_a_passkey_is_registered_once_with_the_link(self):
        token, response = self.enroll()
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual([item.label for item in load_passkeys(passkeys_path(self.data))], ["携帯"])
        self.assertEqual(self.request("GET", f"/enroll/{token}").status, 404)        # 1回きり
        self.assertIn("登録しました", alerts_path(self.data).read_text(encoding="utf-8"))

    def test_a_made_up_or_expired_link_is_refused(self):
        self.assertEqual(self.request("GET", "/enroll/made-up").status, 404)
        token = create_enroll_token(enroll_path(self.data), NOW)
        self.assertEqual(self.request("GET", f"/enroll/{token}", now=NOW + timedelta(minutes=11)).status, 404)
        self.assertEqual(self.request("GET", f"/enroll/{token}").status, 200)

    def test_registration_without_user_verification_is_refused(self):
        _, response = self.enroll(Device(flags=0x01))
        self.assertEqual(response.status, 403)
        self.assertEqual(load_passkeys(passkeys_path(self.data)), [])


class LoginTests(Base):
    def setUp(self):
        super().setUp()
        self.enroll()

    def test_without_a_pass_the_login_page_is_shown(self):
        page = self.request("GET", "/").body.decode()
        self.assertIn("パスキーで開く", page)
        self.assertNotIn("架空のアリス", page)

    def test_a_passkey_opens_the_screen_for_an_hour(self):
        cookie = self.login()
        self.assertIn("人ごと", self.request("GET", "/", cookie=cookie).body.decode())
        self.assertNotIn("人ごと", self.request("GET", "/", cookie=cookie, now=NOW + timedelta(minutes=61)).body.decode())
        self.assertNotIn("人ごと", self.request("GET", "/", cookie="made-up").body.decode())

    def test_the_pass_is_safe_from_scripts_and_other_sites(self):
        response = self.request("POST", "/login", self.assertion("/login/options"))
        cookie = dict(response.headers)["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)
        self.assertTrue(cookie.startswith("__Host-"))

    def test_another_device_cannot_log_in(self):
        stranger = Device()
        stranger.credential_id = self.device.credential_id   # 同じ ID を名乗っても、鍵が違う
        response = self.request("POST", "/login", self.assertion("/login/options", device=stranger))
        self.assertEqual(response.status, 403)
        self.assertNotIn("Set-Cookie", dict(response.headers))

    def test_a_challenge_cannot_be_used_twice(self):
        body = self.assertion("/login/options")
        self.assertEqual(self.request("POST", "/login", body).status, 200)
        self.assertEqual(self.request("POST", "/login", body).status, 403)

    def test_logging_out_ends_the_pass(self):
        cookie = self.login()
        self.request("POST", "/logout", cookie=cookie)
        self.assertNotIn("人ごと", self.request("GET", "/", cookie=cookie).body.decode())


class DashboardTests(Base):
    def setUp(self):
        super().setUp()
        self.enroll()
        self.cookie = self.login()
        create_key(keys_path(self.data), "100", "<script>架空</script>", NOW)
        log = self.data / "logs" / "api-access.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps({"at": NOW.isoformat(), "prefix": "abc", "user_id": "100", "path": "/v1/tables/members", "status": 200,
                                   "rows": 40, "texts": 0, "place": "203.0.113.0/24", "bytes": 2048}) + "\n", encoding="utf-8")

    def test_it_shows_people_machine_and_requests_escaped(self):
        page = self.request("GET", "/", cookie=self.cookie).body.decode()
        for text in ("架空のアリス", "40行", "2.0KB", "/v1/tables/members", "203.0.113.0/24", "✅ neplector", "❌ neplector-api", "91.5%"):
            self.assertIn(text, page)
        self.assertNotIn("<script>架空", page)
        self.assertIn("&lt;script&gt;架空", page)

    def test_it_has_four_tabs_with_tabs_inside_and_a_script_with_the_nonce(self):   # ADR 0056 判断5
        response = self.request("GET", "/", cookie=self.cookie)
        page = response.body.decode()
        for name in ("概要", "アクセス制御", "マシン", "分析", "人ごと", "キー", "知らせ", "問い合わせ", "今", "推移", "量", "情報の種類", "いつ"):
            self.assertIn(f">{name}</a>", page)
        nonce = dict(response.headers)["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
        self.assertIn(f"<script nonce='{nonce}'>", page)
        self.assertNotIn(" style=", page)   # CSP が断るので使わない

    def test_amount_charts_can_be_switched_to_keys(self):   # ADR 0056 判断4
        prefix = load_keys(keys_path(self.data))[0].prefix
        log = self.data / "logs" / "api-access.jsonl"
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": NOW.isoformat(), "prefix": prefix, "user_id": "100", "path": "/v1/meta", "status": 200, "rows": 3}) + "\n")
        page = self.request("GET", "/", cookie=self.cookie).body.decode()
        for text in ("data-pick='person'", "data-pick='key'", "30日の量（人ごと）", "30日の量（キーごと）", "キーごとの今日の量",
                     "&lt;script&gt;架空&lt;/script&gt;（架空のアリス）",   # 今あるキー：名前（持ち主）
                     "消したキー abc…"):                                   # 記録にだけ残るキー
            self.assertIn(text, page)
        self.assertNotIn("<script>架空", page)

    def test_kinds_count_only_answered_requests(self):   # ADR 0056 判断5
        log = self.data / "logs" / "api-access.jsonl"
        with log.open("a", encoding="utf-8") as f:
            for path, status in (("/v1/texts?ids=1", 200), ("/v1/tables/<b>made-up", 404)):
                f.write(json.dumps({"at": NOW.isoformat(), "prefix": "abc", "user_id": "100", "path": path, "status": status, "rows": 1}) + "\n")
        section = self.request("GET", "/", cookie=self.cookie).body.decode().split("id='analysis-kinds'")[1].split("id='analysis-when'")[0]
        self.assertIn("表 members", section)
        self.assertIn("本文", section)
        self.assertIn("架空のアリス", section)          # 誰がどの種類を使うか
        self.assertNotIn("made-up", section)            # 断られた問い合わせの名前は、種類にしない

    def test_keys_list_shows_owner_and_deleted_keys(self):   # ADR 0056 判断5
        prefix = load_keys(keys_path(self.data))[0].prefix
        section = self.request("GET", "/", cookie=self.cookie).body.decode().split("id='access-keys'")[1].split("id='access-alerts'")[0]
        for text in ("&lt;script&gt;架空&lt;/script&gt;", "架空のアリス", f"{prefix}…", "消したキー", "abc…"):
            self.assertIn(text, section)

    def test_machine_history_is_written_and_drawn(self):   # ADR 0056 判断3
        self.app.record_machine(NOW - timedelta(minutes=5))
        self.app.record_machine(NOW)
        rows = [json.loads(line) for line in history_path(self.data).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["load"] for row in rows], [0.1, 0.1])
        page = self.request("GET", "/", cookie=self.cookie).body.decode()
        self.assertIn("class='line l1'", page)

    def test_a_failed_history_write_does_not_stop_the_screen(self):
        blocker = self.data / "admin" / "machine-history.jsonl"
        blocker.mkdir(parents=True)   # ファイルの場所がフォルダになっていて、書けない
        with redirect_stderr(io.StringIO()) as err:
            self.app.record_machine(NOW)
        self.assertIn("書けませんでした", err.getvalue())

    def test_keep_history_stops_when_asked(self):
        stop = threading.Event()
        stop.set()
        keep_history(self.app, stop, every=60)   # 1回書いて、すぐ終わる
        self.assertEqual(len(history_path(self.data).read_text(encoding="utf-8").splitlines()), 1)


class StopTests(Base):
    def setUp(self):
        super().setUp()
        self.enroll()
        self.cookie = self.login()

    def stop(self, csrf, user="100", reason="架空の理由"):
        return self.request("POST", "/stop", urlencode({"user": user, "reason": reason, "csrf": csrf}).encode(), cookie=self.cookie)

    def test_stopping_needs_the_confirm_page(self):
        self.assertEqual(self.request("GET", "/stop?user=100").status, 303)      # 入場券が無い
        page = self.request("GET", "/stop?user=100", cookie=self.cookie)
        self.assertIn("架空のアリス", page.body.decode())
        self.assertEqual(self.stop("wrong").status, 403)
        self.assertEqual(load_stopped(stopped_path(self.data)), {})
        self.assertEqual(self.stop(self.csrf_of(page)).status, 303)
        self.assertEqual(load_stopped(stopped_path(self.data))["100"]["reason"], "架空の理由")
        alert = json.loads(alerts_path(self.data).read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((alert["kind"], alert["user_id"]), ("admin", "100"))
        self.assertNotIn("架空の理由", alert["text"])                            # 理由は DM に載せない（自分のメモ）

    def test_a_bad_user_id_is_refused(self):
        page = self.request("GET", "/stop?user=100", cookie=self.cookie)
        self.assertEqual(self.stop(self.csrf_of(page), user="1; rm").status, 400)
        self.assertEqual(self.request("GET", "/stop?user=abc", cookie=self.cookie).status, 400)


class UnstopTests(Base):
    def setUp(self):
        super().setUp()
        self.enroll()
        self.cookie = self.login()
        stop_user(stopped_path(self.data), "100", "架空", NOW)
        self.csrf = self.csrf_of(self.request("GET", "/unstop?user=100", cookie=self.cookie))

    def test_unstopping_asks_for_the_passkey_again(self):
        extra = {"user": "100", "csrf": self.csrf}
        body = self.assertion("/unstop/options", extra, cookie=self.cookie)
        response = self.request("POST", "/unstop", body, cookie=self.cookie)
        self.assertEqual(self.json_of(response), {"ok": True, "changed": True})
        self.assertEqual(load_stopped(stopped_path(self.data)), {})
        self.assertIn("開け直しました", alerts_path(self.data).read_text(encoding="utf-8"))

    def test_the_pass_alone_cannot_unstop(self):
        response = self.request("POST", "/unstop", {"user": "100", "csrf": self.csrf}, cookie=self.cookie)
        self.assertEqual(response.status, 403)
        self.assertIn("100", load_stopped(stopped_path(self.data)))

    def test_a_login_signature_cannot_be_reused_to_unstop(self):    # 合言葉は目的ごと
        body = self.assertion("/login/options")
        body.update({"user": "100", "csrf": self.csrf})
        self.assertEqual(self.request("POST", "/unstop", body, cookie=self.cookie).status, 403)
        self.assertIn("100", load_stopped(stopped_path(self.data)))

    def test_a_signature_for_another_person_cannot_unstop_this_one(self):
        stop_user(stopped_path(self.data), "200", "架空", NOW)
        body = self.assertion("/unstop/options", {"user": "200", "csrf": self.csrf}, cookie=self.cookie)
        body["user"] = "100"
        self.assertEqual(self.request("POST", "/unstop", body, cookie=self.cookie).status, 403)
        self.assertIn("100", load_stopped(stopped_path(self.data)))

    def test_without_the_pass_or_csrf_nothing_happens(self):
        for cookie, csrf in ((None, self.csrf), (self.cookie, "wrong")):
            response = self.request("POST", "/unstop/options", {"user": "100", "csrf": csrf}, cookie=cookie)
            self.assertEqual(response.status, 403)


class HttpTests(Base):
    def test_over_http_the_gate_and_headers_work(self):
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        server = make_server(self.app, 0)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with self.assertRaises(HTTPError) as caught:
            urlopen(url, timeout=5)
        self.assertEqual(caught.exception.code, 403)
        caught.exception.close()
        with urlopen(Request(url, headers={"Tailscale-User-Login": LOGIN}), timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertEqual(response.headers["Cache-Control"], "no-store")


if __name__ == "__main__":
    unittest.main()
