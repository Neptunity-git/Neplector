"""架空の画像の中身（ADR 0063 判断6。実データは使わない）。

1件ごとに、画像の形（style）・書く文字（lines）・正解の種類（kind）を持つ。
make_images.py がこれを画像にし、run.py が読み取りの結果を lines と比べる。
名前・場所・出来事はすべて作り話。特定のサービスの言葉は入れない（ADR 0001）。
"""

from __future__ import annotations

CASES: list[dict] = [
    {
        "id": "chat_dark",
        "style": "chat_dark",
        "kind": "screenshot",
        "lines": [
            "やまだ  明日の集合って何時だっけ？",
            "すずき  10時に駅前の広場でお願いします",
            "やまだ  了解、雨なら中止？",
            "すずき  小雨なら決行です",
        ],
    },
    {
        "id": "chat_light",
        "style": "chat_light",
        "kind": "screenshot",
        "lines": [
            "課題のファイル、共有フォルダに置きました",
            "締め切りは12月20日の17時です",
            "質問があればこのスレッドに書いてください",
        ],
    },
    {
        "id": "memo",
        "style": "memo",
        "kind": "document",
        "lines": [
            "買い出しメモ",
            "・紙コップ 50個",
            "・お茶 2リットル×6本",
            "・ゴミ袋（45L）",
            "予算 3,000円まで",
        ],
    },
    {
        "id": "timetable",
        "style": "table",
        "kind": "document",
        "lines": [
            "月 | 線形代数 | 英語演習",
            "火 | プログラミング基礎 | 空き",
            "水 | 統計学 | 体育",
            "木 | 空き | 情報倫理",
        ],
    },
    {
        "id": "poster",
        "style": "poster",
        "kind": "illustration",
        "lines": [
            "春のバーベキュー会",
            "4月12日（土）11:00〜",
            "河川敷グラウンド",
            "参加費 500円・雨天中止",
        ],
    },
    {
        "id": "code",
        "style": "code",
        "kind": "screenshot",
        "lines": [
            "def average(values):",
            "    if not values:",
            "        return 0",
            "    return sum(values) / len(values)",
            "print(average([3, 5, 10]))",
        ],
    },
    {
        "id": "receipt",
        "style": "memo",
        "kind": "document",
        "lines": [
            "レシート",
            "おにぎり（鮭）  150円",
            "緑茶 500ml  120円",
            "合計  270円",
        ],
    },
    {
        "id": "mixed_lang",
        "style": "chat_light",
        "kind": "screenshot",
        "lines": [
            "Deadline: 12/20 23:59",
            "レポートは PDF で提出（A4・2枚以内）",
            "Late submissions are not accepted.",
        ],
    },
    {
        "id": "small_text",
        "style": "small",
        "kind": "screenshot",
        "lines": [
            "設定 > 通知 > メンションのみ",
            "この変更は次回のログインから有効になります",
        ],
    },
    {
        "id": "tilted_photo",
        "style": "tilted",
        "kind": "photo",
        "lines": [
            "本日の営業は終了しました",
            "またのお越しをお待ちしております",
        ],
    },
    {
        "id": "drawing",
        "style": "drawing",
        "kind": "illustration",
        "lines": [],
    },
]
