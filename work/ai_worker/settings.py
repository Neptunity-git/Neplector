"""受付の設定（ADR 0063 判断3 の追記）。箱の都合（スレッド数・縮める上限・1枚ずつ）は、ここに書き、Neplector には持たせない。

設定は箱に置く JSON のファイル。書かなかった項目は既定の値になる。知らない項目があれば、書き間違いとして止める。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    listen_host: str = "127.0.0.1"  # 箱の外から呼ばせるときは、箱の住所を書く（通り道は NeoInfra が決める）
    listen_port: int = 8100
    ollama_url: str = "http://127.0.0.1:11434"  # Ollama は箱の中だけで待たせる（OLLAMA_HOST は変えない）
    ocr_model: str = "paddleocr"  # このモデル名の依頼は PaddleOCR で読む
    ocr_lang: str = "japan"
    num_thread: int = 4  # Ollama と PaddleOCR の CPU のスレッド数。多すぎると取り合いで遅くなる（2026-12-03 に40倍）
    max_pixels: int = 1_000_000  # Ollama に渡す前に、この画素数までに縮める（0063 判断6 の追記）
    max_body_bytes: int = 40 * 1024 * 1024  # これより大きい依頼は受けない
    timeout_seconds: float = 600.0  # Ollama の返事を待つ長さ


class SettingsError(ValueError):
    pass


def load_settings(path: Path | None) -> Settings:
    """設定のファイルを読む。`path` が None なら、すべて既定の値。"""
    if path is None:
        return Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SettingsError(f"設定のファイルを読めません: {path}（{error}）") from None
    if not isinstance(data, dict):
        raise SettingsError("設定のファイルは JSON のオブジェクトにしてください")
    known = {field.name: field for field in fields(Settings)}
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise SettingsError(f"知らない設定の項目があります: {', '.join(unknown)}")
    values = {}
    for name, value in data.items():
        expected = type(getattr(Settings(), name))
        if expected is float and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        if isinstance(value, bool) or not isinstance(value, expected):
            raise SettingsError(f"設定の {name} の型が正しくありません（{expected.__name__} にしてください）")
        if expected in (int, float) and value <= 0:
            raise SettingsError(f"設定の {name} は 0 より大きくしてください")
        values[name] = value
    return Settings(**values)
