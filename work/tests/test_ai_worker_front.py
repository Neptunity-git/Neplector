"""AI 係の受付（ADR 0063 判断3 の追記）：振り分け・1枚ずつ・失敗の返し方・HTTP。PaddleOCR と Ollama は偽物。架空の値だけを使う。"""

import base64
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ai_worker.backends import ImageError, UpstreamError
from ai_worker.server import Front, make_server
from ai_worker.settings import Settings, SettingsError, load_settings

PNG = b"\x89PNG\r\n\x1a\nfake-image"
SMALL = b"small"


def data_url(raw: bytes) -> str:
    return f"data:image/png;base64,{base64.b64encode(raw).decode()}"


def chat(model: str, images=(PNG,), text: str = "読んで", **extra) -> bytes:
    content = [{"type": "text", "text": text}] + [{"type": "image_url", "image_url": {"url": data_url(i)}} for i in images]
    return json.dumps({"model": model, "messages": [{"role": "user", "content": content}], **extra}).encode()


class Fakes:
    def __init__(self, ollama_reply=None):
        self.ocr_calls, self.ollama_calls, self.shrink_calls = [], [], []
        self.ollama_reply = ollama_reply or {"message": {"content": "{\"kind\": \"photo\"}"}, "prompt_eval_count": 800, "eval_count": 40}

    def ocr(self, image):
        self.ocr_calls.append(image)
        return "1行目\n2行目"

    def ollama(self, body):
        self.ollama_calls.append(body)
        if isinstance(self.ollama_reply, Exception):
            raise self.ollama_reply
        return self.ollama_reply

    def shrink(self, image, max_pixels):
        self.shrink_calls.append((image, max_pixels))
        return SMALL

    def front(self, settings=Settings(num_thread=3, max_pixels=500)):
        return Front(settings, ocr=self.ocr, ollama=self.ollama, shrink=self.shrink,
                     clock=lambda: 1764900000.5, new_id=lambda: "chatcmpl-test")


class FrontTest(unittest.TestCase):
    def test_ocr_model_reads_original_image(self):
        fakes = Fakes()
        status, reply = fakes.front().handle(chat("paddleocr"))
        self.assertEqual(status, 200)
        self.assertEqual(fakes.ocr_calls, [PNG])
        self.assertEqual((fakes.ollama_calls, fakes.shrink_calls), ([], []))
        self.assertEqual(reply["choices"][0]["message"]["content"], "1行目\n2行目")
        self.assertEqual((reply["model"], reply["id"], reply["created"]), ("paddleocr", "chatcmpl-test", 1764900000))
        self.assertEqual(reply["usage"]["total_tokens"], 0)

    def test_ocr_model_needs_exactly_one_image(self):
        for images in ((), (PNG, PNG)):
            fakes = Fakes()
            status, reply = fakes.front().handle(chat("paddleocr", images=images))
            self.assertEqual(status, 400)
            self.assertIn("1枚", reply["error"]["message"])
            self.assertEqual(fakes.ocr_calls, [])

    def test_ocr_model_name_comes_from_settings(self):
        fakes = Fakes()
        status, _ = fakes.front(Settings(ocr_model="text-reader")).handle(chat("text-reader"))
        self.assertEqual((status, len(fakes.ocr_calls)), (200, 1))

    def test_other_models_go_to_ollama_with_shrunk_images(self):
        fakes = Fakes()
        status, reply = fakes.front().handle(chat("small-vision", temperature=0, response_format={"type": "json_object"}))
        self.assertEqual(status, 200)
        self.assertEqual(fakes.shrink_calls, [(PNG, 500)])
        self.assertEqual(fakes.ocr_calls, [])
        [body] = fakes.ollama_calls
        self.assertEqual(body["model"], "small-vision")
        self.assertEqual(body["messages"][0]["images"], [base64.b64encode(SMALL).decode()])
        self.assertEqual(body["options"], {"num_thread": 3, "temperature": 0.0})
        self.assertEqual(body["format"], "json")
        self.assertEqual(reply["choices"][0]["message"]["content"], "{\"kind\": \"photo\"}")
        self.assertEqual(reply["usage"], {"prompt_tokens": 800, "completion_tokens": 40, "total_tokens": 840})

    def test_text_only_goes_to_ollama(self):
        fakes = Fakes()
        status, _ = fakes.front().handle(chat("small-vision", images=()))
        self.assertEqual((status, fakes.shrink_calls, len(fakes.ollama_calls)), (200, [], 1))

    def test_bad_request(self):
        status, reply = Fakes().front().handle(b"{")
        self.assertEqual(status, 400)
        self.assertEqual(reply["error"]["type"], "invalid_request_error")

    def test_unreadable_image(self):
        fakes = Fakes()
        fakes.ocr = lambda image: (_ for _ in ()).throw(ImageError("画像として読めません"))
        status, reply = fakes.front().handle(chat("paddleocr"))
        self.assertEqual((status, reply["error"]["message"]), (400, "画像として読めません"))

    def test_ollama_failures(self):
        cases = ((UpstreamError("Ollama に届きません（URLError）"), 502),
                 (UpstreamError("Ollama が断りました（HTTP 404）", 404), 404),
                 (UpstreamError("Ollama が断りました（HTTP 500）", 500), 502))
        for error, expected in cases:
            with self.subTest(expected=expected):
                status, reply = Fakes(ollama_reply=error).front().handle(chat("small-vision"))
                self.assertEqual(status, expected)
                self.assertEqual(reply["error"]["type"], "upstream_error")

    def test_broken_ollama_reply_is_502(self):
        status, _ = Fakes(ollama_reply={"message": "x"}).front().handle(chat("small-vision"))
        self.assertEqual(status, 502)

    def test_unexpected_error_is_500_without_content(self):
        fakes = Fakes()

        def broken(image):
            raise RuntimeError("1行目の秘密")

        fakes.ocr = broken
        with self.assertLogs("ai_worker", level="INFO") as logs:
            status, reply = fakes.front().handle(chat("paddleocr"))
        self.assertEqual(status, 500)
        self.assertNotIn("秘密", json.dumps(reply, ensure_ascii=False))
        self.assertNotIn("秘密", "\n".join(logs.output))

    def test_log_has_no_content(self):
        with self.assertLogs("ai_worker", level="INFO") as logs:
            Fakes().front().handle(chat("small-vision", text="とても個人的な文"))
        joined = "\n".join(logs.output)
        self.assertIn("model=small-vision", joined)
        self.assertIn("画像=1枚", joined)
        self.assertNotIn("個人的", joined)
        self.assertNotIn(base64.b64encode(PNG).decode(), joined)

    def test_one_at_a_time(self):
        fakes = Fakes()
        running, most = [0], [0]
        guard = threading.Lock()

        def slow_ocr(image):
            with guard:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.05)
            with guard:
                running[0] -= 1
            return "x"

        fakes.ocr = slow_ocr
        front = fakes.front()
        threads = [threading.Thread(target=front.handle, args=(chat("paddleocr"),)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(most[0], 1)


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.fakes = Fakes()
        settings = Settings(listen_host="127.0.0.1", listen_port=0, max_body_bytes=4096)
        self.server = make_server(settings, self.fakes.front(settings))
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read().decode("utf-8")), response.getheader("Content-Type")
        finally:
            connection.close()

    def test_chat(self):
        status, reply, kind = self.request("POST", "/v1/chat/completions", chat("paddleocr"),
                                           {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(kind, "application/json; charset=utf-8")
        self.assertEqual(reply["choices"][0]["message"]["content"], "1行目\n2行目")

    def test_health(self):
        self.assertEqual(self.request("GET", "/health")[:2], (200, {"status": "ok"}))

    def test_unknown_paths(self):
        self.assertEqual(self.request("GET", "/v1/models")[0], 404)
        self.assertEqual(self.request("POST", "/api/chat", b"{}")[0], 404)

    def test_too_large(self):
        status, reply, _ = self.request("POST", "/v1/chat/completions", b"x" * 5000)
        self.assertEqual(status, 413)
        self.assertEqual(self.fakes.ocr_calls, [])

    def test_bad_json(self):
        self.assertEqual(self.request("POST", "/v1/chat/completions", b"{")[0], 400)


class SettingsTest(unittest.TestCase):
    def write(self, text: str) -> Path:
        folder = Path(tempfile.mkdtemp())
        path = folder / "settings.json"
        path.write_text(text, encoding="utf-8")
        return path

    def test_defaults(self):
        settings = load_settings(None)
        self.assertEqual((settings.listen_host, settings.ollama_url, settings.ocr_model, settings.max_pixels),
                         ("127.0.0.1", "http://127.0.0.1:11434", "paddleocr", 1_000_000))

    def test_reads_file(self):
        settings = load_settings(self.write('{"listen_host": "10.0.0.5", "listen_port": 8200, "num_thread": 2, "timeout_seconds": 30}'))
        self.assertEqual((settings.listen_host, settings.listen_port, settings.num_thread, settings.timeout_seconds),
                         ("10.0.0.5", 8200, 2, 30.0))
        self.assertEqual(settings.max_pixels, 1_000_000)

    def test_rejects(self):
        for text in ('{"num_threads": 2}', '{"num_thread": "2"}', '{"num_thread": true}', '{"max_pixels": 0}',
                     '[]', '{', '{"listen_port": 1.5}'):
            with self.subTest(text=text), self.assertRaises(SettingsError):
                load_settings(self.write(text))

    def test_missing_file(self):
        with self.assertRaises(SettingsError):
            load_settings(Path(tempfile.mkdtemp()) / "none.json")


if __name__ == "__main__":
    unittest.main()
