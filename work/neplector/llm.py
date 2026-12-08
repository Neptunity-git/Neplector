"""AI への接続部。読み取り（`labeling.py`・`reply_reader.py`・`topic_step.py`）に渡す「文字列 → 文字列」の関数（Claude）と、
画像を読む「指示文と画像 → 文字列」の関数（AI 係の受付。ADR 0063 判断3）を作る。

公式 SDK（`anthropic`）は、この関数を実際に作るときにだけ読み込む（ADR 0003）。
テストでは、`client` に偽物を渡すので、SDK が入っていなくても動く。
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_MODEL = "claude-haiku-5-5"   # 読み取り（ADR 0002）。名前の整理は claude-sonnet-5-5
DEFAULT_EFFORT = "medium"            # 考える量。Haiku 5.5 の既定と同じ。実データで測って決める（requirements の未解決事項5）

# 1M トークンあたりの価格（ドル）：(入力, 出力)。Anthropic の公開価格（2026-10-06 時点）。
# Haiku 5.5 は、1回の依頼が10万トークンを超えると $0.50 / $2.50 になる。Neplector の依頼は1回6,000文字までなので、超えない
PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
}


@dataclass
class Usage:
    """呼び出しの使用量。費用の見積もりと、異常（打ち切り・拒否）の数を数える。"""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    truncated: int = 0  # max_tokens で打ち切られた回数
    refused: int = 0  # 安全上の理由で拒否された回数

    def cost_usd(self, model: str) -> float | None:
        """価格表にあるモデルなら、ここまでの費用（ドル）を返す。無ければ None。"""
        prices = PRICES_USD_PER_MTOK.get(model)
        if prices is None:
            return None
        return (self.input_tokens * prices[0] + self.output_tokens * prices[1]) / 1_000_000


def make_claude_llm(
    model: str = DEFAULT_MODEL,
    max_tokens: int = 16000,
    effort: str = DEFAULT_EFFORT,
    client: Any = None,
    usage: Usage | None = None,
) -> Callable[[str], str]:
    """プロンプトを渡すと、Claude の返答の文字列を返す関数を作る。

    - 考える量は `effort`。考えた分も `max_tokens` に数えられるので、上限は返事の長さより大きくとる。
      考えた跡（thinking の部品）は返事の先頭に付くことがあるが、文章（text の部品）だけをつなげて返す
    - `temperature` などの指定は送らない（Haiku 5.5・Sonnet 5.5 では誤りになる）
    - `client` を省略すると、公式 SDK の `anthropic.Anthropic()` を使う（API キーは環境変数 ANTHROPIC_API_KEY）
    - 打ち切り（max_tokens）や拒否（refusal）は、例外にせず、そこまでの文字列を返す。
      JSON として読めなければ、呼ぶ側（`labeling.py` など）が1回だけ聞き直す。回数は `usage` に残る
    - 通信の失敗は、SDK が自動で再試行し、それでもだめなら SDK の例外がそのまま出る（実行を止める）
    """
    if client is None:
        import anthropic  # 遅延読み込み：SDK が無い環境でも、このモジュールを読み込める

        client = anthropic.Anthropic()

    def llm(prompt: str) -> str:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            output_config={"effort": effort},
            messages=[{"role": "user", "content": prompt}],
        )
        if usage is not None:
            usage.calls += 1
            usage.input_tokens += response.usage.input_tokens
            usage.output_tokens += response.usage.output_tokens
            if response.stop_reason == "max_tokens":
                usage.truncated += 1
            elif response.stop_reason == "refusal":
                usage.refused += 1
        return "".join(block.text for block in response.content if block.type == "text")

    return llm


# 受付が中身を見て断った（画像が読めない・依頼が大きすぎる・知らないモデル）。同じ画像を送り直しても読めない
_PERMANENT_STATUSES = (400, 404, 413)

# 画像の先頭の数バイトで種類を見分ける。受付は種類を見ないが、data: の URL の形として書く
_IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


class ImageLlmError(RuntimeError):
    """AI 係の受付で画像を読めなかった。

    `permanent` が真なら、受付が中身を見て断った（同じ画像を送り直しても読めない）。
    偽なら、届かない・時間切れ・受付の中の失敗で、あとで送り直せば読めるかもしれない。
    `answered` が真なら、受付には届いて、受付が失敗を返した（HTTP の 500 など・返事の形の誤り）。
    偽なら、受付に届かない・時間切れ（原因を見る場所が、箱の中か、通り道かで分かれる）。
    文には画像や読んだ文を入れない（状態の番号と、受付が返した理由だけ）。"""

    def __init__(self, message: str, permanent: bool, answered: bool = True) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.answered = answered


def _image_media_type(image: bytes) -> str:
    for signature, media_type in _IMAGE_SIGNATURES:
        if image.startswith(signature):
            return media_type
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def make_image_llm(
    base_url: str,
    model: str,
    json_mode: bool = False,
    timeout: float = 600.0,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> Callable[[str, bytes], str]:
    """指示文と画像1枚を渡すと、AI 係の受付の返事の文字列を返す関数を作る（ADR 0063 判断3）。

    - 受付は OpenAI 互換の `POST {base_url}/v1/chat/completions`。画像は data: の URL（base64）で渡す
    - `model` は受付のモデル名（文字は `paddleocr`、種類と説明は `qwen3.5:4b` など）。どちらかは受付が決める。
      `paddleocr` は指示文を使わない（空の文字列を渡してよい）
    - `json_mode` が真なら、JSON だけを返させる（`response_format` の `json_object`）。読みのぶれを抑えるため、温度は 0
    - `timeout` は秒。受付は1枚ずつ読むので、ほかの画像を待つ時間も入る。長めにとる
    - 読めなければ `ImageLlmError`（`permanent` で送り直す値打ちがあるかがわかる）。再試行はしない（呼ぶ側の順番待ちの表が受け持つ）
    - `opener` はテストで偽物を渡すため（`urllib.request.urlopen` と同じ呼び方）
    """
    url = f"{base_url.rstrip('/')}/v1/chat/completions"

    def image_llm(prompt: str, image: bytes) -> str:
        if not image:
            raise ImageLlmError("画像が空です", permanent=True)
        data_url = f"data:{_image_media_type(image)};base64,{base64.b64encode(image).decode('ascii')}"
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]}],
            "temperature": 0,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(url, json.dumps(body).encode("utf-8"),
                                         {"Content-Type": "application/json"}, method="POST")
        try:
            with opener(request, timeout=timeout) as response:
                data = json.load(response)
        except urllib.error.HTTPError as error:
            reason = _error_reason(error)
            error.close()
            raise ImageLlmError(f"受付が断りました（HTTP {error.code}{'：' + reason if reason else ''}）",
                                permanent=error.code in _PERMANENT_STATUSES) from None
        except (urllib.error.URLError, OSError) as error:  # 届かない・時間切れ
            raise ImageLlmError(f"受付に届きません（{type(error).__name__}）", permanent=False, answered=False) from None
        except ValueError:
            raise ImageLlmError("受付の返事が JSON ではありません", permanent=False) from None
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            content = None
        if not isinstance(content, str):
            raise ImageLlmError("受付の返事の形が正しくありません", permanent=False)
        return content

    return image_llm


def _error_reason(error: urllib.error.HTTPError) -> str:
    """受付が返した理由（`{"error": {"message": …}}`）。受付の理由には画像や読んだ文は入らない。読めなければ空。"""
    try:
        message = json.loads(error.read().decode("utf-8"))["error"]["message"]
    except Exception:
        return ""
    return message[:200] if isinstance(message, str) else ""
