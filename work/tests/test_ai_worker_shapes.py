"""AI 係の受付（ADR 0063 判断3 の追記）：箱の中の Ollama に渡す形・Ollama の返事・受付の返事の形・画像を縮める大きさ。架空の値だけを使う。"""

import base64
import unittest

from ai_worker.request import ChatRequest, Message
from ai_worker.shapes import chat_response, error_body, fit_within, ollama_reply, to_ollama_body

PNG = b"\x89PNG\r\n\x1a\nfake-image"
JPEG = b"\xff\xd8\xff\xe0fake-photo"


def request(**fields) -> ChatRequest:
    base = dict(model="small-vision", messages=(Message("user", "説明して", ()),),
                temperature=None, max_tokens=None, json_mode=False)
    base.update(fields)
    return ChatRequest(**base)


class ToOllamaBodyTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(to_ollama_body(request(), num_thread=4), {
            "model": "small-vision",
            "messages": [{"role": "user", "content": "説明して"}],
            "stream": False,
            "think": False,
            "options": {"num_thread": 4},
        })

    def test_images_and_options(self):
        got = to_ollama_body(request(
            messages=(Message("system", "短く", ()), Message("user", "", (PNG, JPEG))),
            temperature=0.0, max_tokens=300, json_mode=True), num_thread=2)
        self.assertEqual(got, {
            "model": "small-vision",
            "messages": [
                {"role": "system", "content": "短く"},
                {"role": "user", "content": "", "images": [base64.b64encode(PNG).decode(), base64.b64encode(JPEG).decode()]},
            ],
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"num_thread": 2, "temperature": 0.0, "num_predict": 300},
        })

    def test_num_thread_none_is_left_out(self):
        got = to_ollama_body(request(temperature=0.5), num_thread=None)
        self.assertEqual(got["options"], {"temperature": 0.5})


class OllamaReplyTest(unittest.TestCase):
    def test_reads_content_and_counts(self):
        data = {"model": "small-vision", "message": {"role": "assistant", "content": "{\"kind\": \"photo\"}"},
                "done": True, "prompt_eval_count": 812, "eval_count": 41}
        self.assertEqual(ollama_reply(data), ("{\"kind\": \"photo\"}", 812, 41))

    def test_missing_counts_are_zero(self):
        self.assertEqual(ollama_reply({"message": {"content": "はい"}}), ("はい", 0, 0))
        self.assertEqual(ollama_reply({"message": {"content": "はい"}, "prompt_eval_count": None, "eval_count": "x"}),
                         ("はい", 0, 0))

    def test_broken_reply_raises_value_error(self):
        for data in ({}, {"message": "はい"}, {"message": {}}, {"message": {"content": 5}}, [], "text", None):
            with self.subTest(data=data), self.assertRaises(ValueError):
                ollama_reply(data)


class ChatResponseTest(unittest.TestCase):
    def test_openai_shape(self):
        self.assertEqual(chat_response("paddleocr", "1行目\n2行目", 0, 0, created=1764900000, response_id="chatcmpl-abc"), {
            "id": "chatcmpl-abc",
            "object": "chat.completion",
            "created": 1764900000,
            "model": "paddleocr",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "1行目\n2行目"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })

    def test_usage_total(self):
        got = chat_response("small-vision", "x", 812, 41, created=1, response_id="r")
        self.assertEqual(got["usage"], {"prompt_tokens": 812, "completion_tokens": 41, "total_tokens": 853})


class ErrorBodyTest(unittest.TestCase):
    def test_shape(self):
        self.assertEqual(error_body("画像がありません", "invalid_request_error"),
                         {"error": {"message": "画像がありません", "type": "invalid_request_error"}})


class FitWithinTest(unittest.TestCase):
    def test_small_enough_is_unchanged(self):
        self.assertEqual(fit_within(800, 600, 1_000_000), (800, 600))
        self.assertEqual(fit_within(1000, 1000, 1_000_000), (1000, 1000))

    def test_shrinks_keeping_ratio(self):
        self.assertEqual(fit_within(4000, 3000, 1_000_000), (1154, 866))
        self.assertEqual(fit_within(2000, 2000, 1_000_000), (1000, 1000))

    def test_long_screenshot(self):
        self.assertEqual(fit_within(1170, 20000, 1_000_000), (241, 4134))

    def test_result_never_exceeds_limit(self):
        for width, height in ((4001, 2999), (1, 5_000_000), (5_000_000, 1), (3333, 3333), (1080, 2400), (7, 999_999)):
            with self.subTest(size=(width, height)):
                w, h = fit_within(width, height, 1_000_000)
                self.assertLessEqual(w * h, 1_000_000)
                self.assertGreaterEqual(w, 1)
                self.assertGreaterEqual(h, 1)

    def test_very_thin_keeps_one_pixel(self):
        self.assertEqual(fit_within(1, 5_000_000, 1_000_000), (1, 1_000_000))
        self.assertEqual(fit_within(5_000_000, 1, 1_000_000), (1_000_000, 1))

    def test_bad_values(self):
        for args in ((0, 10, 100), (10, -1, 100), (10, 10, 0)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                fit_within(*args)


if __name__ == "__main__":
    unittest.main()
