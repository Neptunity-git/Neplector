"""画像を読む関数（ADR 0063 判断3）：本物の受付（ai_worker）を偽の PaddleOCR・Ollama で立て、HTTP で呼ぶ。架空の値だけを使う。"""

import base64
import io
import json
import threading
import unittest
import urllib.error

from ai_worker.backends import ImageError, UpstreamError
from ai_worker.server import Front, make_server
from ai_worker.settings import Settings
from neplector.llm import ImageLlmError, _image_media_type, make_image_llm

PNG = b"\x89PNG\r\n\x1a\nfake-image"


class FakeBox:
    """受付の後ろの PaddleOCR と Ollama の偽物。"""

    def __init__(self):
        self.ocr_calls, self.ollama_calls = [], []
        self.ollama_result = {"message": {"content": '{"kind": "photo", "description": "机の上の本"}'}}

    def ocr(self, image):
        self.ocr_calls.append(image)
        return "1行目\n2行目"

    def ollama(self, body):
        self.ollama_calls.append(body)
        if isinstance(self.ollama_result, Exception):
            raise self.ollama_result
        return self.ollama_result

    def shrink(self, image, max_pixels):
        if image == b"broken":
            raise ImageError("画像が読めません")
        return image


class ThroughFrontTest(unittest.TestCase):
    def setUp(self):
        self.box = FakeBox()
        settings = Settings(listen_host="127.0.0.1", listen_port=0, max_body_bytes=4096)
        front = Front(settings, ocr=self.box.ocr, ollama=self.box.ollama, shrink=self.box.shrink)
        self.server = make_server(settings, front)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"  # 末尾の / は付いていてもよい

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_ocr_model_gets_original_image(self):
        read = make_image_llm(self.base, "paddleocr", timeout=5)
        self.assertEqual(read("", PNG), "1行目\n2行目")
        self.assertEqual(self.box.ocr_calls, [PNG])
        self.assertEqual(self.box.ollama_calls, [])

    def test_describe_model_gets_prompt_image_and_json_mode(self):
        read = make_image_llm(self.base, "qwen3.5:4b", json_mode=True, timeout=5)
        self.assertEqual(read("種類を教えて", PNG), '{"kind": "photo", "description": "机の上の本"}')
        body = self.box.ollama_calls[0]
        self.assertEqual(body["model"], "qwen3.5:4b")
        self.assertEqual(body["messages"][0]["content"], "種類を教えて")
        self.assertEqual(base64.b64decode(body["messages"][0]["images"][0]), PNG)
        self.assertEqual(body["format"], "json")
        self.assertEqual(body["options"]["temperature"], 0)

    def test_without_json_mode(self):
        make_image_llm(self.base, "qwen3.5:4b", timeout=5)("説明して", PNG)
        self.assertNotIn("format", self.box.ollama_calls[0])

    def test_unreadable_image_is_permanent(self):
        with self.assertRaises(ImageLlmError) as caught:
            make_image_llm(self.base, "qwen3.5:4b", timeout=5)("説明して", b"broken")
        self.assertTrue(caught.exception.permanent)
        self.assertIn("HTTP 400", str(caught.exception))
        self.assertIn("画像が読めません", str(caught.exception))

    def test_unknown_model_is_permanent(self):
        self.box.ollama_result = UpstreamError("Ollama が断りました（HTTP 404）", 404)
        with self.assertRaises(ImageLlmError) as caught:
            make_image_llm(self.base, "no-such-model", timeout=5)("説明して", PNG)
        self.assertTrue(caught.exception.permanent)

    def test_too_large_is_permanent(self):
        with self.assertRaises(ImageLlmError) as caught:
            make_image_llm(self.base, "paddleocr", timeout=5)("", b"x" * 5000)
        self.assertTrue(caught.exception.permanent)
        self.assertIn("HTTP 413", str(caught.exception))

    def test_ollama_down_is_not_permanent(self):
        self.box.ollama_result = UpstreamError("Ollama に届きません（URLError）")
        with self.assertRaises(ImageLlmError) as caught:
            make_image_llm(self.base, "qwen3.5:4b", timeout=5)("説明して", PNG)
        self.assertFalse(caught.exception.permanent)
        self.assertIn("HTTP 502", str(caught.exception))

    def test_empty_image_is_refused_without_calling(self):
        with self.assertRaises(ImageLlmError) as caught:
            make_image_llm(self.base, "paddleocr", timeout=5)("", b"")
        self.assertTrue(caught.exception.permanent)
        self.assertEqual(self.box.ocr_calls, [])


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class ReplyShapeTest(unittest.TestCase):
    def call_with(self, raw: bytes):
        return make_image_llm("http://box", "paddleocr", opener=lambda request, timeout: FakeResponse(raw))("", PNG)

    def test_not_json(self):
        with self.assertRaises(ImageLlmError) as caught:
            self.call_with(b"<html>")
        self.assertFalse(caught.exception.permanent)

    def test_wrong_shape(self):
        for raw in (b"{}", b'{"choices": []}', b'{"choices": [{"message": {"content": 3}}]}', b"[1]"):
            with self.subTest(raw=raw), self.assertRaises(ImageLlmError):
                self.call_with(raw)

    def test_request_shape(self):
        seen = {}

        def opener(request, timeout):
            seen["url"], seen["timeout"] = request.full_url, timeout
            seen["body"] = json.loads(request.data)
            return FakeResponse(json.dumps({"choices": [{"message": {"content": "読めた"}}]}).encode())

        self.assertEqual(make_image_llm("http://box:8100", "paddleocr", timeout=42, opener=opener)("", PNG), "読めた")
        self.assertEqual(seen["url"], "http://box:8100/v1/chat/completions")
        self.assertEqual(seen["timeout"], 42)
        image_part = seen["body"]["messages"][0]["content"][1]
        self.assertEqual(image_part["image_url"]["url"], "data:image/png;base64," + base64.b64encode(PNG).decode())
        self.assertNotIn("response_format", seen["body"])

    def test_unreachable_or_timeout_is_not_permanent(self):
        for error in (urllib.error.URLError("refused"), TimeoutError("timed out")):
            def opener(request, timeout, error=error):
                raise error

            with self.subTest(error=type(error).__name__), self.assertRaises(ImageLlmError) as caught:
                make_image_llm("http://box", "paddleocr", opener=opener)("", PNG)
            self.assertFalse(caught.exception.permanent)
            self.assertFalse(caught.exception.answered)
            self.assertIn(type(error).__name__, str(caught.exception))

    def test_http_error_without_reason(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 500, "x", {}, io.BytesIO(b"not json"))

        with self.assertRaises(ImageLlmError) as caught:
            make_image_llm("http://box", "paddleocr", opener=opener)("", PNG)
        self.assertEqual(str(caught.exception), "受付が断りました（HTTP 500）")
        self.assertFalse(caught.exception.permanent)
        self.assertTrue(caught.exception.answered)   # 届いて、受付が失敗を返した

    def test_media_types(self):
        self.assertEqual(_image_media_type(PNG), "image/png")
        self.assertEqual(_image_media_type(b"\xff\xd8\xff\xe0rest"), "image/jpeg")
        self.assertEqual(_image_media_type(b"GIF89a..."), "image/gif")
        self.assertEqual(_image_media_type(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertEqual(_image_media_type(b"something"), "application/octet-stream")


if __name__ == "__main__":
    unittest.main()
