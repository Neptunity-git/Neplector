"""受付を動かす（ADR 0063 判断3 の追記）。箱の中で `python -m ai_worker --settings 設定.json` のように使う。"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .backends import PaddleOcr, ollama_chat, shrink
from .server import Front, make_server
from .settings import SettingsError, load_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai_worker", description="AI 係の受付（PaddleOCR と Ollama への振り分け）")
    parser.add_argument("--settings", type=Path, help="設定の JSON のファイル（無ければ、すべて既定の値）")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = load_settings(args.settings)
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 2
    logging.info("PaddleOCR を用意しています（数秒かかります）")
    ocr = PaddleOcr(settings.ocr_lang, settings.num_thread)
    front = Front(settings, ocr=ocr, ollama=ollama_chat(settings.ollama_url, settings.timeout_seconds), shrink=shrink)
    server = make_server(settings, front)
    logging.info("受付を始めました: %s:%d", settings.listen_host, settings.listen_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
