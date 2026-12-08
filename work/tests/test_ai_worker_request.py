"""AI 係の受付（ADR 0063 判断3 の追記）：OpenAI 互換の依頼（`POST /v1/chat/completions` の本文）を読む。架空の値だけを使う。"""

import base64
import json
import unittest

from ai_worker.request import BadRequest, ChatRequest, Message, parse_chat_request

PNG = b"\x89PNG\r\n\x1a\nfake-image"
JPEG = b"\xff\xd8\xff\xe0fake-photo"


def data_url(raw: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def body(**fields) -> bytes:
    base = {"model": "small-vision", "messages": [{"role": "user", "content": "こんにちは"}]}
    base.update(fields)
    return json.dumps(base, ensure_ascii=False).encode("utf-8")


class ParseBasicsTest(unittest.TestCase):
    def test_text_only(self):
        got = parse_chat_request(body())
        self.assertEqual(got, ChatRequest(model="small-vision",
                                          messages=(Message(role="user", text="こんにちは", images=()),),
                                          temperature=None, max_tokens=None, json_mode=False))

    def test_parts_with_images_keep_order(self):
        got = parse_chat_request(body(messages=[
            {"role": "system", "content": "短く答える"},
            {"role": "user", "content": [
                {"type": "text", "text": "1行目"},
                {"type": "image_url", "image_url": {"url": data_url(PNG)}},
                {"type": "text", "text": "2行目"},
                {"type": "image_url", "image_url": data_url(JPEG, "image/jpeg")},
            ]},
        ]))
        self.assertEqual(got.messages, (
            Message(role="system", text="短く答える", images=()),
            Message(role="user", text="1行目\n2行目", images=(PNG, JPEG)),
        ))

    def test_image_only_part_list_has_empty_text(self):
        got = parse_chat_request(body(messages=[
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_url(PNG)}}]}]))
        self.assertEqual(got.messages, (Message(role="user", text="", images=(PNG,)),))

    def test_assistant_role_is_allowed(self):
        got = parse_chat_request(body(messages=[
            {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]))
        self.assertEqual([m.role for m in got.messages], ["user", "assistant", "user"])

    def test_options(self):
        got = parse_chat_request(body(temperature=0, max_tokens=300, response_format={"type": "json_object"}))
        self.assertEqual((got.temperature, got.max_tokens, got.json_mode), (0.0, 300, True))
        self.assertIsInstance(got.temperature, float)

    def test_options_null_and_text_format(self):
        got = parse_chat_request(body(temperature=None, max_tokens=None, response_format={"type": "text"}))
        self.assertEqual((got.temperature, got.max_tokens, got.json_mode), (None, None, False))
        got = parse_chat_request(body(response_format=None, temperature=0.7))
        self.assertEqual((got.temperature, got.json_mode), (0.7, False))

    def test_unknown_keys_are_ignored(self):
        got = parse_chat_request(body(user="someone", top_p=0.9, stream=False))
        self.assertEqual(got.model, "small-vision")

    def test_returns_tuples(self):
        got = parse_chat_request(body(messages=[
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_url(PNG)}}]}]))
        self.assertIsInstance(got.messages, tuple)
        self.assertIsInstance(got.messages[0].images, tuple)


class ParseRejectsTest(unittest.TestCase):
    def assertBad(self, raw: bytes):
        with self.assertRaises(BadRequest) as caught:
            parse_chat_request(raw)
        self.assertTrue(str(caught.exception))  # 理由の文がある
        return caught.exception

    def test_bad_request_is_value_error(self):
        self.assertTrue(issubclass(BadRequest, ValueError))

    def test_not_json(self):
        self.assertBad(b"{not json")
        self.assertBad(b"\xff\xfe")
        self.assertBad(b"")

    def test_not_object(self):
        self.assertBad(b"[]")
        self.assertBad(b'"text"')

    def test_model(self):
        self.assertBad(json.dumps({"messages": [{"role": "user", "content": "a"}]}).encode())
        self.assertBad(body(model=""))
        self.assertBad(body(model=5))

    def test_messages(self):
        self.assertBad(json.dumps({"model": "m"}).encode())
        self.assertBad(body(messages=[]))
        self.assertBad(body(messages="a"))
        self.assertBad(body(messages=["a"]))
        self.assertBad(body(messages=[{"role": "tool", "content": "a"}]))
        self.assertBad(body(messages=[{"content": "a"}]))
        self.assertBad(body(messages=[{"role": "user"}]))
        self.assertBad(body(messages=[{"role": "user", "content": 5}]))

    def test_parts(self):
        self.assertBad(body(messages=[{"role": "user", "content": ["a"]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [{"type": "audio", "data": "x"}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [{"type": "text"}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [{"type": "text", "text": 1}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [{"type": "image_url"}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [{"type": "image_url", "image_url": 5}]}]))

    def test_image_must_be_inline_base64(self):
        # 箱はインターネットに出ない。URL の画像を取りに行かない
        error = self.assertBad(body(messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]))
        self.assertNotIn("example.com", str(error))  # 理由に依頼の中身を入れない
        self.assertBad(body(messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png,rawtext"}}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,@@not-base64@@"}}]}]))
        self.assertBad(body(messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,"}}]}]))

    def test_stream_is_not_supported(self):
        self.assertBad(body(stream=True))

    def test_temperature(self):
        self.assertBad(body(temperature="0"))
        self.assertBad(body(temperature=True))

    def test_max_tokens(self):
        self.assertBad(body(max_tokens=0))
        self.assertBad(body(max_tokens=-1))
        self.assertBad(body(max_tokens=1.5))
        self.assertBad(body(max_tokens=True))

    def test_response_format(self):
        self.assertBad(body(response_format={"type": "json_schema"}))
        self.assertBad(body(response_format="json"))
        self.assertBad(body(response_format={}))

    def test_message_text_is_not_in_error(self):
        error = self.assertBad(body(messages=[{"role": "secret-role-value", "content": "a"}]))
        self.assertNotIn("secret-role-value", str(error))


if __name__ == "__main__":
    unittest.main()
