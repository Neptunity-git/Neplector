"""受付が受け取る依頼（OpenAI 互換の chat.completions の本文）を読む（ADR 0063 判断3 の追記）。画像は data: の URL（base64）だけを受ける。"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass


class BadRequest(ValueError):
    pass


@dataclass(frozen=True)
class Message:
    role: str
    text: str
    images: tuple[bytes, ...]


@dataclass(frozen=True)
class ChatRequest:
    model: str
    messages: tuple[Message, ...]
    temperature: float | None
    max_tokens: int | None
    json_mode: bool


def _bad(reason: str) -> BadRequest:
    return BadRequest(reason)


def _parse_data_url(url: str) -> bytes:
    prefix, sep, rest = url.partition(",")
    if not sep:
        raise _bad("画像の URL は data: の形式でなければなりません")
    if not prefix.startswith("data:") or not prefix.endswith(";base64"):
        raise _bad("画像の URL は data: の形式でなければなりません")
    try:
        data = base64.b64decode(rest, validate=True)
    except (binascii.Error, ValueError):
        raise _bad("画像の base64 が読めません")
    if not data:
        raise _bad("画像の中身が空です")
    return data


def _parse_message(msg: dict) -> Message:
    role = msg.get("role")
    if not isinstance(role, str) or role not in ("system", "user", "assistant"):
        raise _bad("role が正しくありません")
    content = msg.get("content")
    if isinstance(content, str):
        return Message(role=role, text=content, images=())
    if not isinstance(content, list):
        raise _bad("content が正しくありません")
    texts: list[str] = []  # type: ignore[variable-annotation]
    images: list[bytes] = []  # type: ignore[variable-annotation]
    for part in content:
        if not isinstance(part, dict):
            raise _bad("content の部品が正しくありません")
        ptype = part.get("type")
        if ptype == "text":
            text = part.get("text")
            if not isinstance(text, str):
                raise _bad("text の部品が正しくありません")
            texts.append(text)
        elif ptype == "image_url":
            image_url = part.get("image_url")
            if isinstance(image_url, dict):
                url = image_url.get("url")
            else:
                url = image_url
            if not isinstance(url, str):
                raise _bad("image_url の部品が正しくありません")
            images.append(_parse_data_url(url))
        else:
            raise _bad("content の部品の type が正しくありません")
    return Message(role=role, text="\n".join(texts), images=tuple(images))


def parse_chat_request(body: bytes) -> ChatRequest:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _bad("依頼の本文が読めません")
    if not isinstance(data, dict):
        raise _bad("依頼の本文が辞書でなければなりません")
    model = data.get("model")
    if not isinstance(model, str) or not model:
        raise _bad("model がありません")
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        raise _bad("messages がありません")
    if data.get("stream") is True:
        raise _bad("stream は使えません")
    temperature = data.get("temperature")
    if temperature is None:
        temperature = None
    elif isinstance(temperature, bool):
        raise _bad("temperature が正しくありません")
    elif isinstance(temperature, (int, float)):
        temperature = float(temperature)
    else:
        raise _bad("temperature が正しくありません")
    max_tokens = data.get("max_tokens")
    if max_tokens is None:
        max_tokens = None
    elif isinstance(max_tokens, bool):
        raise _bad("max_tokens が正しくありません")
    elif isinstance(max_tokens, int) and max_tokens >= 1:
        max_tokens = max_tokens
    else:
        raise _bad("max_tokens が正しくありません")
    response_format = data.get("response_format")
    if response_format is None:
        json_mode = False
    elif isinstance(response_format, dict):
        rtype = response_format.get("type")
        if rtype == "json_object":
            json_mode = True
        elif rtype == "text":
            json_mode = False
        else:
            raise _bad("response_format が正しくありません")
    else:
        raise _bad("response_format が正しくありません")
    parsed_messages: list[Message] = []  # type: ignore[variable-annotation]
    for msg in messages:
        if not isinstance(msg, dict):
            raise _bad("messages の中身が正しくありません")
        parsed_messages.append(_parse_message(msg))
    return ChatRequest(
        model=model,
        messages=tuple(parsed_messages),
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=json_mode,
    )
