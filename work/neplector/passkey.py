"""パスキー（WebAuthn）の確かめと、登録したパスキーの置き場（ADR 0054 判断2）。

- 署名の確かめは、もう入っている `cryptography` で行う。新しい部品は足さない
- 端末が本人を確かめた印（UV。指紋・顔・PIN）が無ければ通さない。触れただけ（UP だけ）では通さない
- 受ける鍵の種類：ES256（-7）・RS256（-257。Windows Hello が使うことがある）・Ed25519（-8）
- 端末の種類の証明（attestation）は見ない（"none" を頼む）。誰の端末かは、機械の上で作った登録の住所で決まる
- 公開鍵だけを data/admin/passkeys.json に置く。秘密の鍵は端末から出ない

ここは外から届く形を読むところなので、読めない・知らない形は、すべて PasskeyError にして通さない。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

FLAG_UP = 0x01   # 触れた
FLAG_UV = 0x04   # 本人を確かめた（指紋・顔・PIN）
FLAG_AT = 0x40   # 登録のときの、鍵の情報が付いている
ALGORITHMS = (-7, -257, -8)
LABEL_LIMIT = 40


class PasskeyError(Exception):
    """確かめに通らなかった。理由は運営者の記録用（画面には細かく出さない）。"""


# ---- 小さな道具 ----

def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def from_b64url(text: object) -> bytes:
    if not isinstance(text, str) or len(text) > 100_000:
        raise PasskeyError("base64url の文字列ではありません")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as error:
        raise PasskeyError("base64url として読めません") from error


def _cbor(data: bytes, at: int = 0, depth: int = 0) -> tuple[object, int]:
    """CBOR（パスキーが使う、JSON に似た2進の形）を1つ読む。(値, 次の位置)。パスキーに出てくる形だけを読む。"""
    if depth > 8:
        raise PasskeyError("CBOR が深すぎます")
    if at >= len(data):
        raise PasskeyError("CBOR が途中で切れています")
    head = data[at]
    major, info = head >> 5, head & 0x1F
    at += 1
    if info < 24:
        number = info
    elif info in (24, 25, 26, 27):
        size = 1 << (info - 24)
        if at + size > len(data):
            raise PasskeyError("CBOR が途中で切れています")
        number = int.from_bytes(data[at:at + size], "big")
        at += size
    else:
        raise PasskeyError("知らない CBOR の形です（長さの決まっていない形など）")
    if major == 0:
        return number, at
    if major == 1:
        return -1 - number, at
    if major in (2, 3):
        if at + number > len(data):
            raise PasskeyError("CBOR が途中で切れています")
        raw = data[at:at + number]
        if major == 2:
            return raw, at + number
        try:
            return raw.decode("utf-8"), at + number
        except UnicodeDecodeError as error:
            raise PasskeyError("CBOR の文字が読めません") from error
    if major == 4:
        if number > len(data):
            raise PasskeyError("CBOR の配列が長すぎます")
        items = []
        for _ in range(number):
            item, at = _cbor(data, at, depth + 1)
            items.append(item)
        return items, at
    if major == 5:
        if number > len(data):
            raise PasskeyError("CBOR の表が長すぎます")
        table: dict = {}
        for _ in range(number):
            key, at = _cbor(data, at, depth + 1)
            if not isinstance(key, (int, str)) or key in table:
                raise PasskeyError("CBOR の表の見出しが読めません")
            table[key], at = _cbor(data, at, depth + 1)
        return table, at
    if major == 7 and info in (20, 21, 22):
        return {20: False, 21: True, 22: None}[info], at
    raise PasskeyError("知らない CBOR の形です")


def cbor_loads(data: bytes) -> object:
    value, end = _cbor(data)
    if end != len(data):
        raise PasskeyError("CBOR のあとに余計なものがあります")
    return value


# ---- 公開鍵 ----

def _verifier(cose: bytes):
    """COSE の形の公開鍵から、署名を確かめる関数を作る。受けない種類なら PasskeyError。"""
    key = cbor_loads(cose)
    if not isinstance(key, dict):
        raise PasskeyError("公開鍵の形が違います")
    kty, alg = key.get(1), key.get(3)
    try:
        if kty == 2 and alg == -7 and key.get(-1) == 1:
            x, y = key.get(-2), key.get(-3)
            if not isinstance(x, bytes) or not isinstance(y, bytes) or len(x) != 32 or len(y) != 32:
                raise PasskeyError("ES256 の鍵の形が違います")
            public = ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()
            return lambda signature, signed: public.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
        if kty == 3 and alg == -257:
            n, e = key.get(-1), key.get(-2)
            if not isinstance(n, bytes) or not isinstance(e, bytes) or len(n) < 256:
                raise PasskeyError("RS256 の鍵の形が違います（2048 ビットより短いものは受けない）")
            public = rsa.RSAPublicNumbers(int.from_bytes(e, "big"), int.from_bytes(n, "big")).public_key()
            return lambda signature, signed: public.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
        if kty == 1 and alg == -8 and key.get(-1) == 6:
            x = key.get(-2)
            if not isinstance(x, bytes) or len(x) != 32:
                raise PasskeyError("Ed25519 の鍵の形が違います")
            public = Ed25519PublicKey.from_public_bytes(x)
            return lambda signature, signed: public.verify(signature, signed)
    except ValueError as error:   # 曲線の上に無い点など
        raise PasskeyError("公開鍵が正しくありません") from error
    raise PasskeyError(f"受けない種類の鍵です（kty={kty}・alg={alg}）")


# ---- 確かめ ----

@dataclass(frozen=True)
class _AuthData:
    flags: int
    sign_count: int
    credential_id: bytes = b""
    public_key: bytes = b""   # COSE の形のまま


def _auth_data(raw: bytes, rp_id: str, registering: bool) -> _AuthData:
    if len(raw) < 37:
        raise PasskeyError("認証のデータが短すぎます")
    if not hmac.compare_digest(raw[:32], hashlib.sha256(rp_id.encode("utf-8")).digest()):
        raise PasskeyError("別の住所のためのパスキーです")
    flags = raw[32]
    sign_count = struct.unpack(">I", raw[33:37])[0]
    if not flags & FLAG_UP:
        raise PasskeyError("端末に触れた印（UP）がありません")
    if not flags & FLAG_UV:
        raise PasskeyError("端末が本人を確かめた印（UV）がありません")
    if not registering:
        return _AuthData(flags, sign_count)
    if not flags & FLAG_AT or len(raw) < 55:
        raise PasskeyError("登録のデータに鍵がありません")
    length = struct.unpack(">H", raw[53:55])[0]
    if length < 16 or length > 1023 or len(raw) < 55 + length:
        raise PasskeyError("パスキーの ID の長さが違います")
    credential_id = raw[55:55 + length]
    _, end = _cbor(raw, 55 + length)   # 公開鍵の終わりを探す（そのあとは拡張の情報）
    return _AuthData(flags, sign_count, credential_id, raw[55 + length:end])


def _client_data(raw: bytes, kind: str, challenge: bytes, origin: str) -> None:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PasskeyError("ブラウザのデータが読めません") from error
    if not isinstance(data, dict) or data.get("type") != kind:
        raise PasskeyError("ブラウザのデータの種類が違います")
    if not hmac.compare_digest(from_b64url(data.get("challenge")), challenge):
        raise PasskeyError("合言葉（challenge）が違います")
    if data.get("origin") != origin:
        raise PasskeyError("別の住所のページから来ました")
    if data.get("crossOrigin") is True:
        raise PasskeyError("別の住所のページに埋め込まれていました")


@dataclass(frozen=True)
class NewPasskey:
    credential_id: bytes
    public_key: bytes   # COSE の形
    sign_count: int


def verify_registration(client_data_json: bytes, attestation_object: bytes, challenge: bytes, origin: str, rp_id: str) -> NewPasskey:
    """登録（navigator.credentials.create）の答えを確かめる。"""
    _client_data(client_data_json, "webauthn.create", challenge, origin)
    attestation = cbor_loads(attestation_object)
    if not isinstance(attestation, dict) or not isinstance(attestation.get("authData"), bytes):
        raise PasskeyError("登録のデータの形が違います")
    auth = _auth_data(attestation["authData"], rp_id, registering=True)
    _verifier(auth.public_key)   # 受けない種類の鍵なら、ここで断る
    return NewPasskey(auth.credential_id, auth.public_key, auth.sign_count)


def verify_assertion(public_key: bytes, stored_count: int, client_data_json: bytes, authenticator_data: bytes, signature: bytes,
                     challenge: bytes, origin: str, rp_id: str) -> int:
    """本人の確かめ（navigator.credentials.get）の答えを確かめる。新しい署名の回数を返す。"""
    _client_data(client_data_json, "webauthn.get", challenge, origin)
    auth = _auth_data(authenticator_data, rp_id, registering=False)
    try:
        _verifier(public_key)(signature, authenticator_data + hashlib.sha256(client_data_json).digest())
    except InvalidSignature as error:
        raise PasskeyError("署名が合いません") from error
    if (auth.sign_count or stored_count) and auth.sign_count <= stored_count:
        raise PasskeyError("署名の回数が増えていません（パスキーが写し取られたおそれ）")
    return auth.sign_count


# ---- 合言葉（challenge） ----

class Challenges:
    """1回きり・5分だけ使える合言葉。何のための合言葉か（purpose）も合わせて覚える。プログラムの中だけに持つ。"""

    LIFETIME = timedelta(minutes=5)
    LIMIT = 100   # 覚えておく数の上限（開くたびに増えすぎないように）

    def __init__(self) -> None:
        self._items: dict[bytes, tuple[str, datetime]] = {}

    def issue(self, purpose: str, now: datetime) -> bytes:
        self._items = {value: item for value, item in self._items.items() if item[1] > now}
        while len(self._items) >= self.LIMIT:
            self._items.pop(next(iter(self._items)))
        value = secrets.token_bytes(32)
        self._items[value] = (purpose, now + self.LIFETIME)
        return value

    def take(self, client_data_json: bytes, purpose: str, now: datetime) -> bytes:
        """ブラウザのデータに入っている合言葉を取り出し、1回で使い切る。知らない・期限切れ・別の目的なら PasskeyError。"""
        try:
            value = from_b64url(json.loads(client_data_json.decode("utf-8")).get("challenge"))
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError) as error:
            raise PasskeyError("ブラウザのデータが読めません") from error
        item = self._items.pop(value, None)
        if item is None or item[1] <= now or item[0] != purpose:
            raise PasskeyError("合言葉が無いか、切れています。開き直してください")
        return value


# ---- 置き場 ----

@dataclass(frozen=True)
class StoredPasskey:
    credential_id: str   # base64url
    public_key: str      # base64url（COSE の形）
    sign_count: int
    label: str
    created_at: str


def passkeys_path(data: Path) -> Path:
    return Path(data) / "admin" / "passkeys.json"


def enroll_path(data: Path) -> Path:
    return Path(data) / "admin" / "enroll.json"


def _replace(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def load_passkeys(path: Path) -> list[StoredPasskey]:
    """壊れたファイルは例外にする（黙って誰も入れない・誰でも入れる、にしない）。"""
    if not path.is_file():
        return []
    return [StoredPasskey(**item) for item in json.loads(path.read_text(encoding="utf-8"))["passkeys"]]


def _save(path: Path, passkeys: list[StoredPasskey]) -> None:
    _replace(path, {"passkeys": [asdict(item) for item in passkeys]})


def check_label(label: str) -> str:
    label = " ".join(str(label).split())
    if not label or len(label) > LABEL_LIMIT:
        raise ValueError(f"名前は1〜{LABEL_LIMIT}文字で書いてください")
    return label


def add_passkey(path: Path, new: NewPasskey, label: str, now: datetime) -> StoredPasskey:
    passkeys = load_passkeys(path)
    credential_id = b64url(new.credential_id)
    if any(item.credential_id == credential_id for item in passkeys):
        raise ValueError("このパスキーは、もう登録してあります")
    stored = StoredPasskey(credential_id, b64url(new.public_key), new.sign_count, check_label(label),
                           now.astimezone(timezone.utc).isoformat())
    _save(path, [*passkeys, stored])
    return stored


def remove_passkey(path: Path, start: str) -> StoredPasskey | None:
    """ID の先頭（8文字以上）で消す。2つ以上に当たるときは消さない。"""
    if len(start) < 8:
        raise ValueError("ID の先頭を8文字以上書いてください")
    passkeys = load_passkeys(path)
    found = [item for item in passkeys if item.credential_id.startswith(start)]
    if len(found) != 1:
        return None
    _save(path, [item for item in passkeys if item is not found[0]])
    return found[0]


def set_sign_count(path: Path, credential_id: str, count: int) -> None:
    passkeys = load_passkeys(path)
    _save(path, [StoredPasskey(item.credential_id, item.public_key, count, item.label, item.created_at)
                 if item.credential_id == credential_id else item for item in passkeys])


# ---- 登録の住所（機械の上のコマンドが作る。10分・1回きり） ----

ENROLL_LIFETIME = timedelta(minutes=10)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()   # 住所そのものは残さない


def _load_enroll(path: Path, now: datetime) -> dict[str, str]:
    if not path.is_file():
        return {}
    tokens = json.loads(path.read_text(encoding="utf-8")).get("tokens", {})
    return {digest: until for digest, until in tokens.items() if datetime.fromisoformat(until) > now}


def create_enroll_token(path: Path, now: datetime) -> str:
    token = secrets.token_urlsafe(32)
    tokens = _load_enroll(path, now)
    tokens[_digest(token)] = (now + ENROLL_LIFETIME).astimezone(timezone.utc).isoformat()
    _replace(path, {"tokens": tokens})
    return token


def enroll_token_valid(path: Path, token: str, now: datetime) -> bool:
    if not token or len(token) > 100:
        return False
    return _digest(token) in _load_enroll(path, now)


def use_enroll_token(path: Path, token: str, now: datetime) -> bool:
    """使い切る。使えたら True。"""
    tokens = _load_enroll(path, now)
    if not token or tokens.pop(_digest(token), None) is None:
        return False
    _replace(path, {"tokens": tokens})
    return True
