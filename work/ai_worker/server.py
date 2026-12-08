"""受付の本体（ADR 0063 判断3 の追記）。1つのポートで OpenAI 互換の `POST /v1/chat/completions` を待つ。

- モデル名が設定の `ocr_model`（`paddleocr`）なら、渡された画像1枚を PaddleOCR で元の大きさのまま読み、読めた行を改行でつないで返す
- それ以外は、画像を `max_pixels` までに縮めてから、箱の中の Ollama に回す
- 同時に読むのは1枚ずつ（順番に待たせる）。`GET /health` は読んでいる最中でもすぐ返す
- 画像と文は書き残さない。記録に出すのは、モデル名・画像の枚数・大きさ・かかった時間・成否だけ
"""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
import uuid
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .backends import ImageError, UpstreamError
from .request import BadRequest, ChatRequest, parse_chat_request
from .settings import Settings
from .shapes import chat_response, error_body, ollama_reply, to_ollama_body

log = logging.getLogger("ai_worker")

CHAT_PATH = "/v1/chat/completions"


class Front:
    """HTTP を除いた受付の中身。外の部品は引数で受け取る（テストでは偽物を渡す）。"""

    def __init__(self, settings: Settings, ocr: Callable[[bytes], str], ollama: Callable[[dict], object],
                 shrink: Callable[[bytes, int], bytes], clock: Callable[[], float] = time.time,
                 new_id: Callable[[], str] = lambda: f"chatcmpl-{uuid.uuid4().hex}") -> None:
        self._settings = settings
        self._ocr = ocr
        self._ollama = ollama
        self._shrink = shrink
        self._clock = clock
        self._new_id = new_id
        self._one_at_a_time = threading.Lock()

    def handle(self, body: bytes) -> tuple[int, dict]:
        """依頼の本文を受け、(HTTP の状態, 返す辞書) を返す。"""
        started = time.monotonic()
        model, images, size = "-", 0, len(body)
        try:
            request = parse_chat_request(body)
            model = request.model
            images = sum(len(message.images) for message in request.messages)
            with self._one_at_a_time:
                status, reply = 200, self._read(request)
        except BadRequest as error:
            status, reply = 400, error_body(str(error), "invalid_request_error")
        except ImageError as error:
            status, reply = 400, error_body(str(error), "invalid_request_error")
        except UpstreamError as error:
            status = 404 if error.status == 404 else 502
            reply = error_body(str(error) if status == 502 else "モデルが見つかりません", "upstream_error")
        except Exception as error:  # 受付を止めない。例外の文には読んだ中身が入りうるので、種類と場所だけを出す
            places = " < ".join(f"{frame.filename.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}:{frame.lineno}"
                                for frame in reversed(traceback.extract_tb(error.__traceback__)[-4:]))
            log.error("読めませんでした（%s）場所: %s", type(error).__name__, places)
            status, reply = 500, error_body(f"受付の中で失敗しました（{type(error).__name__}）", "server_error")
        log.info("model=%s 画像=%d枚 大きさ=%.1fKB 状態=%d %.1f秒",
                 model, images, size / 1024, status, time.monotonic() - started)
        return status, reply

    def _read(self, request: ChatRequest) -> dict:
        if request.model == self._settings.ocr_model:
            images = [image for message in request.messages for image in message.images]
            if len(images) != 1:
                raise BadRequest(f"{self._settings.ocr_model} には画像を1枚だけ渡してください")
            content, prompt_tokens, completion_tokens = self._ocr(images[0]), 0, 0
        else:
            messages = tuple(replace(message, images=tuple(self._shrink(image, self._settings.max_pixels)
                                                           for image in message.images))
                             for message in request.messages)
            data = self._ollama(to_ollama_body(replace(request, messages=messages), self._settings.num_thread))
            try:
                content, prompt_tokens, completion_tokens = ollama_reply(data)
            except ValueError:
                raise UpstreamError("Ollama の返事の形が正しくありません") from None
        return chat_response(request.model, content, prompt_tokens, completion_tokens,
                             created=int(self._clock()), response_id=self._new_id())


def make_server(settings: Settings, front: Front) -> ThreadingHTTPServer:
    """受付の HTTP のサーバーを作る（まだ待ち受けは始めない。`serve_forever()` で始める）。"""

    class Handler(BaseHTTPRequestHandler):
        server_version = "ai-worker"
        sys_version = ""

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok"})
            else:
                self._send(404, error_body("ありません", "not_found"))

        def do_POST(self) -> None:
            if self.path != CHAT_PATH:
                self._send(404, error_body("ありません", "not_found"))
                return
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                self._send(411, error_body("Content-Length が要ります", "invalid_request_error"))
                return
            if int(length) > settings.max_body_bytes:
                self.close_connection = True  # 本文は読まずに閉じる
                self._send(413, error_body("依頼が大きすぎます", "invalid_request_error"))
                return
            body = self.rfile.read(int(length))
            self._send(*front.handle(body))

        def _send(self, status: int, data: dict) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args) -> None:  # 標準の記録は出さない（Front が1行ずつ出す）
            pass

    server = ThreadingHTTPServer((settings.listen_host, settings.listen_port), Handler)
    server.daemon_threads = True
    return server
