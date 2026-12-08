"""パスキーの確かめ（ADR 0054 判断2）。テストの中で架空の端末を作り、本物と同じ形で署名させる。"""

import hashlib
import json
import struct
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from neplector.passkey import (
    FLAG_AT, FLAG_UP, FLAG_UV, Challenges, PasskeyError, add_passkey, b64url, cbor_loads, create_enroll_token,
    enroll_token_valid, from_b64url, load_passkeys, remove_passkey, set_sign_count, use_enroll_token, verify_assertion,
    verify_registration,
)

ORIGIN = "https://admin-host.example.ts.net"
RP_ID = "admin-host.example.ts.net"
NOW = datetime(2026, 11, 17, 3, 0, tzinfo=timezone.utc)


def cbor(value) -> bytes:
    """テスト用の小さな CBOR の書き手。"""
    def head(major, number):
        if number < 24:
            return bytes([major << 5 | number])
        for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if number < 1 << (8 * size):
                return bytes([major << 5 | info]) + number.to_bytes(size, "big")
        raise ValueError
    if value is None:
        return bytes([0xF6])
    if isinstance(value, bool):
        return bytes([0xF5 if value else 0xF4])
    if isinstance(value, int):
        return head(0, value) if value >= 0 else head(1, -1 - value)
    if isinstance(value, bytes):
        return head(2, len(value)) + value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return head(3, len(raw)) + raw
    if isinstance(value, list):
        return head(4, len(value)) + b"".join(cbor(item) for item in value)
    if isinstance(value, dict):
        return head(5, len(value)) + b"".join(cbor(k) + cbor(v) for k, v in value.items())
    raise TypeError(value)


class Device:
    """架空の端末（パスキーを持つ携帯・PC）。"""

    def __init__(self, kind="es256", rp_id=RP_ID, flags=FLAG_UP | FLAG_UV, counter=0):
        self.kind, self.rp_id, self.flags, self.counter = kind, rp_id, flags, counter
        self.credential_id = bytes(range(1, 33))
        if kind == "es256":
            self.key = ec.generate_private_key(ec.SECP256R1())
            numbers = self.key.public_key().public_numbers()
            self.cose = cbor({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})
        elif kind == "rs256":
            self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            numbers = self.key.public_key().public_numbers()
            self.cose = cbor({1: 3, 3: -257, -1: numbers.n.to_bytes(256, "big"), -2: numbers.e.to_bytes(3, "big")})
        else:
            self.key = Ed25519PrivateKey.generate()
            from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
            self.cose = cbor({1: 1, 3: -8, -1: 6, -2: self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)})

    def client_data(self, kind, challenge, origin=ORIGIN, **extra):
        return json.dumps({"type": kind, "challenge": b64url(challenge), "origin": origin, **extra}).encode()

    def create(self, challenge, origin=ORIGIN):
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([self.flags | FLAG_AT]) + struct.pack(">I", self.counter)
                + bytes(16) + struct.pack(">H", len(self.credential_id)) + self.credential_id + self.cose)
        return self.client_data("webauthn.create", challenge, origin), cbor({"fmt": "none", "attStmt": {}, "authData": auth})

    def sign(self, challenge, origin=ORIGIN, **extra):
        self.counter += 1 if self.counter else 0
        auth = hashlib.sha256(self.rp_id.encode()).digest() + bytes([self.flags]) + struct.pack(">I", self.counter)
        client = self.client_data("webauthn.get", challenge, origin, **extra)
        signed = auth + hashlib.sha256(client).digest()
        if self.kind == "es256":
            signature = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
        elif self.kind == "rs256":
            signature = self.key.sign(signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            signature = self.key.sign(signed)
        return client, auth, signature


def register(device, challenge=b"c" * 32):
    return verify_registration(*device.create(challenge), challenge, ORIGIN, RP_ID)


class RegistrationTests(unittest.TestCase):
    def test_each_kind_of_key_registers_and_signs_in(self):
        for kind in ("es256", "rs256", "ed25519"):
            with self.subTest(kind):
                device = Device(kind)
                new = register(device)
                self.assertEqual(new.credential_id, device.credential_id)
                challenge = b"g" * 32
                self.assertEqual(verify_assertion(new.public_key, 0, *device.sign(challenge), challenge, ORIGIN, RP_ID), 0)

    def test_registration_without_user_verification_is_refused(self):   # 触れただけ（指紋・顔・PIN なし）
        with self.assertRaises(PasskeyError):
            register(Device(flags=FLAG_UP))

    def test_registration_for_another_address_is_refused(self):
        device = Device(rp_id="evil.example")
        with self.assertRaises(PasskeyError):
            register(device)
        with self.assertRaises(PasskeyError):
            verify_registration(*Device().create(b"c" * 32, origin="https://evil.example"), b"c" * 32, ORIGIN, RP_ID)

    def test_a_wrong_challenge_or_kind_is_refused(self):
        device = Device()
        client, attestation = device.create(b"c" * 32)
        with self.assertRaises(PasskeyError):
            verify_registration(client, attestation, b"d" * 32, ORIGIN, RP_ID)
        client = device.client_data("webauthn.get", b"c" * 32)
        with self.assertRaises(PasskeyError):
            verify_registration(client, attestation, b"c" * 32, ORIGIN, RP_ID)

    def test_an_unknown_key_type_is_refused(self):
        device = Device()
        device.cose = cbor({1: 2, 3: -36, -1: 3, -2: b"x" * 66, -3: b"y" * 66})   # ES512 は受けない
        with self.assertRaises(PasskeyError):
            register(device)

    def test_a_point_not_on_the_curve_is_refused(self):
        device = Device()
        device.cose = cbor({1: 2, 3: -7, -1: 1, -2: b"\x01" * 32, -3: b"\x02" * 32})
        with self.assertRaises(PasskeyError):
            register(device)

    def test_broken_data_is_refused_not_crashed(self):
        for broken in (b"", b"\xff", b"\xa1", b"\x9f\x01\xff", cbor([1, 2]), cbor({"authData": b"short"}), b"\xbf"):
            with self.subTest(broken), self.assertRaises(PasskeyError):
                verify_registration(Device().client_data("webauthn.create", b"c" * 32), broken, b"c" * 32, ORIGIN, RP_ID)


class AssertionTests(unittest.TestCase):
    def setUp(self):
        self.device = Device()
        self.key = register(self.device).public_key
        self.challenge = b"g" * 32

    def check(self, client, auth, signature, stored=0, challenge=None):
        return verify_assertion(self.key, stored, client, auth, signature, challenge or self.challenge, ORIGIN, RP_ID)

    def test_a_good_signature_passes(self):
        self.assertEqual(self.check(*self.device.sign(self.challenge)), 0)

    def test_another_devices_signature_is_refused(self):
        with self.assertRaises(PasskeyError):
            self.check(*Device().sign(self.challenge))

    def test_a_changed_message_is_refused(self):
        client, auth, signature = self.device.sign(self.challenge)
        with self.assertRaises(PasskeyError):
            self.check(client.replace(b"webauthn.get", b"webauthn.get", 1) + b" ", auth, signature)

    def test_without_user_verification_is_refused(self):
        self.device.flags = FLAG_UP
        with self.assertRaises(PasskeyError):
            self.check(*self.device.sign(self.challenge))

    def test_another_origin_or_embedding_is_refused(self):
        with self.assertRaises(PasskeyError):
            self.check(*self.device.sign(self.challenge, origin="https://evil.example"))
        with self.assertRaises(PasskeyError):
            self.check(*self.device.sign(self.challenge, crossOrigin=True))

    def test_a_wrong_challenge_is_refused(self):
        with self.assertRaises(PasskeyError):
            self.check(*self.device.sign(b"x" * 32))

    def test_a_counter_that_goes_back_is_refused(self):   # パスキーが写し取られたしるし
        self.device.counter = 5
        self.assertEqual(self.check(*self.device.sign(self.challenge), stored=4), 6)
        with self.assertRaises(PasskeyError):
            self.check(*self.device.sign(self.challenge), stored=10)

    def test_a_bad_signature_shape_is_refused_not_crashed(self):
        client, auth, _ = self.device.sign(self.challenge)
        with self.assertRaises(PasskeyError):
            self.check(client, auth, b"not a signature")


class ChallengeTests(unittest.TestCase):
    def client(self, value):
        return json.dumps({"challenge": b64url(value)}).encode()

    def test_a_challenge_is_used_once_for_its_purpose(self):
        challenges = Challenges()
        value = challenges.issue("login", NOW)
        with self.assertRaises(PasskeyError):
            challenges.take(self.client(value), "unstop:100", NOW)   # 目的が違うと使えず、使い切られる
        value = challenges.issue("login", NOW)
        self.assertEqual(challenges.take(self.client(value), "login", NOW), value)
        with self.assertRaises(PasskeyError):
            challenges.take(self.client(value), "login", NOW)

    def test_a_challenge_expires(self):
        challenges = Challenges()
        value = challenges.issue("login", NOW)
        with self.assertRaises(PasskeyError):
            challenges.take(self.client(value), "login", NOW + timedelta(minutes=6))

    def test_unknown_or_broken_is_refused(self):
        with self.assertRaises(PasskeyError):
            Challenges().take(self.client(b"z" * 32), "login", NOW)
        with self.assertRaises(PasskeyError):
            Challenges().take(b"{", "login", NOW)

    def test_the_number_kept_is_limited(self):
        challenges = Challenges()
        for _ in range(Challenges.LIMIT + 20):
            challenges.issue("login", NOW)
        self.assertLessEqual(len(challenges._items), Challenges.LIMIT)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "admin" / "passkeys.json"

    def test_add_list_count_and_remove(self):
        new = register(Device())
        stored = add_passkey(self.path, new, "  携帯  ", NOW)
        self.assertEqual(stored.label, "携帯")
        self.assertEqual(load_passkeys(self.path), [stored])
        with self.assertRaises(ValueError):
            add_passkey(self.path, new, "同じもの", NOW)
        set_sign_count(self.path, stored.credential_id, 7)
        self.assertEqual(load_passkeys(self.path)[0].sign_count, 7)
        self.assertEqual(from_b64url(load_passkeys(self.path)[0].public_key), new.public_key)
        with self.assertRaises(ValueError):
            remove_passkey(self.path, "short")
        self.assertEqual(remove_passkey(self.path, stored.credential_id[:8]).label, "携帯")
        self.assertEqual(load_passkeys(self.path), [])

    def test_a_broken_file_is_an_error_not_an_empty_list(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_passkeys(self.path)

    def test_a_bad_label_is_refused(self):
        with self.assertRaises(ValueError):
            add_passkey(self.path, register(Device()), " ", NOW)


class EnrollTokenTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "admin" / "enroll.json"

    def test_a_token_works_once_for_ten_minutes(self):
        token = create_enroll_token(self.path, NOW)
        self.assertNotIn(token, self.path.read_text(encoding="utf-8"))   # 住所そのものは残さない
        self.assertTrue(enroll_token_valid(self.path, token, NOW + timedelta(minutes=9)))
        self.assertFalse(enroll_token_valid(self.path, token, NOW + timedelta(minutes=11)))
        self.assertFalse(enroll_token_valid(self.path, "guess", NOW))
        self.assertTrue(use_enroll_token(self.path, token, NOW))
        self.assertFalse(use_enroll_token(self.path, token, NOW))
        self.assertFalse(enroll_token_valid(self.path, token, NOW))

    def test_no_file_means_no_token(self):
        self.assertFalse(enroll_token_valid(self.path, "anything", NOW))
        self.assertFalse(use_enroll_token(self.path, "", NOW))


class CborTests(unittest.TestCase):
    def test_reads_what_passkeys_use(self):
        value = {1: 2, -1: b"\x00\x01", "s": "文字", "list": [0, 23, 24, 255, 65536, 2 ** 40], "b": True, "n": None}
        self.assertEqual(cbor_loads(cbor(value)), value)

    def test_refuses_trailing_bytes_and_deep_nesting(self):
        with self.assertRaises(PasskeyError):
            cbor_loads(cbor(1) + b"\x00")
        deep = 0
        for _ in range(20):
            deep = [deep]
        with self.assertRaises(PasskeyError):
            cbor_loads(cbor(deep))

    def test_refuses_a_length_longer_than_the_data(self):
        with self.assertRaises(PasskeyError):
            cbor_loads(b"\x5a\xff\xff\xff\xff")
        with self.assertRaises(PasskeyError):
            cbor_loads(b"\x9a\xff\xff\xff\xff")


if __name__ == "__main__":
    unittest.main()
