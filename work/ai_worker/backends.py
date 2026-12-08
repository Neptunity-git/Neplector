"""受付が使う外の部品（ADR 0063 判断3 の追記）：PaddleOCR・箱の中の Ollama・Pillow（画像を縮める）。

どれも、使うときにだけ import する（テストや、部品の無い機械でも、ほかの部分が読み込めるように）。
画像はメモリの上だけで扱い、ディスクに書かない。
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

from .shapes import fit_within


class ImageError(ValueError):
    """画像として読めない（依頼する側の誤り）。"""


class UpstreamError(RuntimeError):
    """Ollama が返事をしない・断った。`status` は Ollama の HTTP の状態（返事が無ければ None）。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class PaddleOcr:
    """PaddleOCR を1回だけ用意して使い回す（用意に数秒かかる）。元の大きさのまま読む。"""

    def __init__(self, lang: str, threads: int) -> None:
        from paddleocr import PaddleOCR

        self._engine = PaddleOCR(
            lang=lang,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            cpu_threads=threads,
        )

    def __call__(self, image: bytes) -> str:
        import cv2
        import numpy

        array = cv2.imdecode(numpy.frombuffer(image, dtype=numpy.uint8), cv2.IMREAD_COLOR)
        if array is None:
            raise ImageError("画像として読めません")
        texts: list[str] = []
        for result in self._engine.predict(array):
            texts.extend(result["rec_texts"])
        return "\n".join(texts)


def ollama_chat(base_url: str, timeout: float):
    """Ollama の `/api/chat` に辞書を渡し、返事の辞書を返す関数を作る。"""

    def call(body: dict) -> object:
        try:
            return _post(body)
        except UpstreamError as error:
            # 考える機能の無いモデルは think を受けないことがある（実験の run.py と同じ扱い）
            if error.status == 400 and "think" in body:
                return _post({key: value for key, value in body.items() if key != "think"})
            raise

    def _post(body: dict) -> object:
        request = urllib.request.Request(f"{base_url.rstrip('/')}/api/chat", json.dumps(body).encode("utf-8"),
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            error.close()
            raise UpstreamError(f"Ollama が断りました（HTTP {error.code}）", error.code) from None
        except (urllib.error.URLError, OSError) as error:
            raise UpstreamError(f"Ollama に届きません（{type(error).__name__}）") from None
        except ValueError:
            raise UpstreamError("Ollama の返事が JSON ではありません") from None

    return call


def shrink(image: bytes, max_pixels: int) -> bytes:
    """画像が `max_pixels` より大きければ、縦横の比を保って縮め、PNG にして返す。小さければ元のまま返す。"""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(image)) as opened:
            width, height = opened.size
            if width * height <= max_pixels:
                return image
            target = fit_within(width, height, max_pixels)
            opened.draft("RGB", target)  # JPEG は、読むときから小さく読む（速い）
            picture = ImageOps.exif_transpose(opened)
            target = fit_within(*picture.size, max_pixels)
            if picture.mode in ("RGBA", "LA", "P"):
                picture = picture.convert("RGBA")
                background = Image.new("RGBA", picture.size, (255, 255, 255, 255))
                picture = Image.alpha_composite(background, picture)
            picture = picture.convert("RGB").resize(target, Image.Resampling.LANCZOS)
            out = io.BytesIO()
            picture.save(out, format="PNG")
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise ImageError(f"画像として読めません（{type(error).__name__}）") from None
