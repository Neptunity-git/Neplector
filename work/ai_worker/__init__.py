"""AI 係の箱に置く「受付」（ADR 0063 判断3 の追記）。

1つのポートで OpenAI 互換の `POST /v1/chat/completions` を待ち、モデル名が文字用（`paddleocr`）なら
受付の中の PaddleOCR で、それ以外は箱の中の Ollama に回して読む。`neplector` とは互いに読み込まない。
渡された画像と返した文は書き残さない（記録に出すのは、かかった時間・大きさ・成否だけ）。
"""
