"""受付の形を作る・読む（ADR 0063 判断3 の追記）。箱の中の Ollama に渡す形、Ollama の返事、受付の返事（OpenAI 互換）、画像を縮める大きさ。"""

from __future__ import annotations

import base64
import math

from .request import ChatRequest


def to_ollama_body(request: ChatRequest, num_thread: int | None) -> dict:
    messages = []
    for m in request.messages:
        msg = {"role": m.role, "content": m.text}
        if m.images:
            msg["images"] = [base64.b64encode(img).decode("ascii") for img in m.images]
        messages.append(msg)

    body: dict = {
        "model": request.model,
        "messages": messages,
        "stream": False,
        "think": False,
    }
    if request.json_mode:
        body["format"] = "json"

    options: dict = {}
    if num_thread is not None:
        options["num_thread"] = num_thread
    if request.temperature is not None:
        options["temperature"] = request.temperature
    if request.max_tokens is not None:
        options["num_predict"] = request.max_tokens
    body["options"] = options
    return body


def ollama_reply(data: object) -> tuple[str, int, int]:
    if not isinstance(data, dict):
        raise ValueError("Ollama の返事が辞書ではありません")
    message = data.get("message")
    if not isinstance(message, dict):
        raise ValueError("Ollama の返事に message がありません")
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("Ollama の返事の content が文字列ではありません")

    prompt_tokens = data.get("prompt_eval_count")
    if not isinstance(prompt_tokens, int) or isinstance(prompt_tokens, bool):
        prompt_tokens = 0
    completion_tokens = data.get("eval_count")
    if not isinstance(completion_tokens, int) or isinstance(completion_tokens, bool):
        completion_tokens = 0

    return content, prompt_tokens, completion_tokens


def chat_response(model: str, content: str, prompt_tokens: int, completion_tokens: int, created: int, response_id: str) -> dict:
    return {
        "id": response_id,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def error_body(message: str, kind: str) -> dict:
    return {"error": {"message": message, "type": kind}}


def fit_within(width: int, height: int, max_pixels: int) -> tuple[int, int]:
    if width < 1 or height < 1 or max_pixels < 1:
        raise ValueError("幅・高さ・上限画素数は1以上である必要があります")
    if width * height <= max_pixels:
        return width, height
    scale = math.sqrt(max_pixels / (width * height))
    w = max(1, math.floor(width * scale))
    h = max(1, math.floor(height * scale))
    if w * h > max_pixels:
        if w <= h:
            h = max_pixels // w
        else:
            w = max_pixels // h
    return w, h
