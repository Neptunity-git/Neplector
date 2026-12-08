"""実験：家の機械の AI で、画像の文字と中身をどれだけ正しく・速く読めるか（ADR 0063 判断6）。

AI 係の箱（`neplector-ai`）の中で動かす。標準の道具だけで動き、PaddleOCR は入っていれば使う。
- 文字の読み取り：PaddleOCR（PP-OCRv5・日本語）
- 種類・説明・文字：Ollama のモデル（画像を読めるもの）
架空の画像（make_images.py が images/ に作る）は、cases.py の文字と比べて誤りの率を出す。
photos/ に置いた写真（発案者が自分で撮ったもの。Discord の画像は置かない）は、正解が無いので、説明と時間だけを出す。
結果は results-<日時>.md（架空の画像）と results-photos-<日時>.md（Git に入れない）に書く。

使い方：
    python3 run.py --models qwen3.5:2b,qwen3.5:4b [--no-ocr] [--ollama http://127.0.0.1:11434]
"""

from __future__ import annotations

import argparse
import base64
import json
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from cases import CASES

HERE = Path(__file__).resolve().parent
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
THREADS = 4  # AI 係の箱の CPU の数（NeoInfra ADR 0008）

# 本番の指示文の元になる。特定のサービスの言葉は入れない（ADR 0001）
PROMPT = """この画像について、次の形の JSON だけを返してください。ほかの文は書かないでください。
{"kind": "photo | screenshot | illustration | document | other のどれか",
 "description": "何が写っているかを、日本語で1〜2文",
 "text": "写っている文字を、そのまま書き写したもの。改行は \\n。文字が無ければ空の文字列"}"""


def normalize(text: str) -> str:
    """比べるために、全角・半角をそろえ、空白と改行を除く。"""
    return "".join(unicodedata.normalize("NFKC", text).lower().split())


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def error_rate(expected: str, got: str) -> str:
    """文字の誤りの率（CER）。0% が全部正しい。正解に文字が無いときは、読んだ（でっち上げた）文字数。"""
    e, g = normalize(expected), normalize(got)
    if not e:
        return "文字なし（正しい）" if not g else f"文字なしなのに {len(g)}字"
    return f"{edit_distance(e, g) / len(e):.0%}"


def ask_ollama(base: str, model: str, image: Path, think_off: bool = True) -> tuple[dict, float]:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT, "images": [base64.b64encode(image.read_bytes()).decode()]}],
        "stream": False,
        "format": "json",
        # 箱の CPU は4スレッド。Ollama は土台の CPU を数えて多めに動かし、取り合いで40倍遅くなった（2026-12-03）
        "options": {"temperature": 0, "num_thread": THREADS},
    }
    if think_off:
        body["think"] = False
    request = urllib.request.Request(f"{base}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        if think_off and error.code == 400:  # 考える機能の無いモデルは think を受けないことがある
            return ask_ollama(base, model, image, think_off=False)
        raise
    seconds = time.monotonic() - start
    content = data.get("message", {}).get("content", "")
    try:
        parsed = json.loads(content[content.index("{"): content.rindex("}") + 1])
    except ValueError:
        parsed = {"kind": "（JSON でない）", "description": content[:200], "text": ""}
    return parsed, seconds


class Ocr:
    """PaddleOCR を1回だけ用意して使い回す。"""

    def __init__(self) -> None:
        from paddleocr import PaddleOCR  # 入っていないときは --no-ocr で飛ばす

        start = time.monotonic()
        self.engine = PaddleOCR(
            lang="japan",
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            cpu_threads=THREADS,
        )
        self.load_seconds = time.monotonic() - start

    def read(self, image: Path) -> tuple[str, float]:
        start = time.monotonic()
        texts: list[str] = []
        for result in self.engine.predict(str(image)):
            texts.extend(result["rec_texts"])
        return "\n".join(texts), time.monotonic() - start


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", default="qwen3.5:2b", help="Ollama のモデル名をカンマで区切る")
    parser.add_argument("--ollama", default="http://127.0.0.1:11434")
    parser.add_argument("--no-ocr", action="store_true", help="PaddleOCR を使わない")
    args = parser.parse_args()
    models = [m for m in args.models.split(",") if m]

    ocr = None if args.no_ocr else Ocr()
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out = [f"# 画像の読み取りの実験 {stamp}", "", f"- モデル：{', '.join(models) or 'なし'}"]
    if ocr:
        out.append(f"- PaddleOCR の準備：{ocr.load_seconds:.1f}秒")
    out.append("")

    totals: dict[str, list[float]] = {}
    for case in CASES:
        image = HERE / "images" / f"{case['id']}.png"
        expected = "\n".join(case["lines"])
        out += [f"## {case['id']}（正解の種類：{case['kind']}）", ""]
        if ocr:
            text, seconds = ocr.read(image)
            totals.setdefault("PaddleOCR", []).append(seconds)
            out.append(f"- **PaddleOCR**：誤り {error_rate(expected, text)}・{seconds:.1f}秒")
            out.append(f"  - 読んだ文字：`{text.replace(chr(10), ' / ')}`")
        for model in models:
            parsed, seconds = ask_ollama(args.ollama, model, image)
            totals.setdefault(model, []).append(seconds)
            kind = parsed.get("kind", "")
            mark = "○" if kind == case["kind"] else "×"
            out.append(f"- **{model}**：種類 {kind}（{mark}）・誤り {error_rate(expected, str(parsed.get('text', '')))}・{seconds:.1f}秒")
            out.append(f"  - 説明：{parsed.get('description', '')}")
            out.append(f"  - 読んだ文字：`{str(parsed.get('text', '')).replace(chr(10), ' / ')}`")
        out.append("")
        print(f"読んだ：{case['id']}")

    out += ["## 1枚あたりの時間（平均）", ""]
    for name, seconds in totals.items():
        out.append(f"- {name}：{sum(seconds) / len(seconds):.1f}秒（{len(seconds)}枚）")
    path = HERE / f"results-{stamp}.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"書いた：{path.name}")

    photos = sorted(p for p in (HERE / "photos").glob("*") if p.suffix.lower() in IMAGE_SUFFIXES) if (HERE / "photos").is_dir() else []
    if photos:
        lines = [f"# 写真（正解なし）{stamp}", ""]
        for photo in photos:
            lines += [f"## {photo.name}", ""]
            for model in models:
                parsed, seconds = ask_ollama(args.ollama, model, photo)
                lines.append(f"- **{model}**：種類 {parsed.get('kind', '')}・{seconds:.1f}秒")
                lines.append(f"  - 説明：{parsed.get('description', '')}")
            lines.append("")
            print(f"読んだ：{photo.name}")
        path = HERE / f"results-photos-{stamp}.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"書いた：{path.name}")


if __name__ == "__main__":
    main()
