"""AI 係の受付（ADR 0063 判断3 の追記）：Ollama の呼び方（127.0.0.1 の偽物の Ollama で）と、画像を縮める（Pillow があるときだけ）。"""

import io
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ai_worker.backends import ImageError, UpstreamError, ollama_chat, shrink

try:
    from PIL import Image
except ImportError:
    Image = None


class FakeOllama:
    """`/api/chat` に届いた本文を覚え、決めた返事を返す。"""

    def __init__(self, replies):
        self.bodies = []
        self.replies = list(replies)  # (状態, 本文のバイト列) を順に返す
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                fake.bodies.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                status, raw = fake.replies.pop(0)
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class OllamaChatTest(unittest.TestCase):
    def fake(self, *replies):
        fake = FakeOllama(replies)
        self.addCleanup(fake.close)
        return fake

    def test_posts_body_and_returns_reply(self):
        fake = self.fake((200, b'{"message": {"content": "ok"}}'))
        got = ollama_chat(fake.url, timeout=5)({"model": "m", "think": False})
        self.assertEqual(got, {"message": {"content": "ok"}})
        self.assertEqual(fake.bodies, [("/api/chat", {"model": "m", "think": False})])

    def test_retries_without_think_on_400(self):
        fake = self.fake((400, b'{"error": "does not support thinking"}'), (200, b'{"message": {"content": "ok"}}'))
        got = ollama_chat(fake.url, timeout=5)({"model": "m", "think": False})
        self.assertEqual(got["message"]["content"], "ok")
        self.assertEqual([body for _, body in fake.bodies], [{"model": "m", "think": False}, {"model": "m"}])

    def test_http_error_keeps_status(self):
        fake = self.fake((404, b'{"error": "model not found"}'))
        with self.assertRaises(UpstreamError) as caught:
            ollama_chat(fake.url, timeout=5)({"model": "m"})
        self.assertEqual(caught.exception.status, 404)

    def test_not_json(self):
        fake = self.fake((200, b"<html>"))
        with self.assertRaises(UpstreamError) as caught:
            ollama_chat(fake.url, timeout=5)({"model": "m"})
        self.assertIsNone(caught.exception.status)

    def test_unreachable(self):
        with socket.socket() as probe:  # 空いているポートを見つけ、閉じてから呼ぶ（誰も待っていない）
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(UpstreamError) as caught:
            ollama_chat(f"http://127.0.0.1:{port}", timeout=5)({"model": "m"})
        self.assertIsNone(caught.exception.status)


@unittest.skipIf(Image is None, "Pillow が無い（受付の箱にだけ入れる）")
class ShrinkTest(unittest.TestCase):
    def picture(self, size, mode="RGB", format="PNG") -> bytes:
        out = io.BytesIO()
        Image.new(mode, size, (200, 30, 30) if mode == "RGB" else None).save(out, format=format)
        return out.getvalue()

    def test_small_is_unchanged(self):
        raw = self.picture((100, 50))
        self.assertIs(shrink(raw, 5000), raw)

    def test_large_is_shrunk_to_png(self):
        got = Image.open(io.BytesIO(shrink(self.picture((400, 300), format="JPEG"), 12_000)))
        self.assertEqual((got.format, got.size, got.mode), ("PNG", (126, 94), "RGB"))

    def test_transparent_becomes_white(self):
        got = Image.open(io.BytesIO(shrink(self.picture((200, 200), mode="RGBA"), 2_500)))
        self.assertEqual(got.size, (50, 50))
        self.assertEqual(got.getpixel((10, 10)), (255, 255, 255))

    def test_not_an_image(self):
        with self.assertRaises(ImageError):
            shrink(b"not an image", 100)


if __name__ == "__main__":
    unittest.main()
