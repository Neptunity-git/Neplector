"""応答先の読み取りの実験に使う、架空の会話と正解（実データは入れない）。

1行 = 1つの発言：(書いた人, 時刻, 本文, 返信ボタンの先, 正解, 分類)
- 書いた人は "A"〜"E"（AI にはメンバーA〜E として見える）
- 返信ボタンの先は "m3" のような番号。使っていなければ None
- 正解は、認める答えの一覧。1つの答えは (種類, 先の決め方, 先の番号の集合)
  - 種類：new（新しく話し始めた）・continuation（自分の直前の発言の続き）・reply（前の発言を受けた）
  - 先の決め方："exact"＝集合と一致、"within"＝空でなく、すべて集合の中
- 分類：結果を分けて数えるための印
"""

NEW = [("new", "exact", set())]


def cont(*targets):
    return ("continuation", "within", set(targets))


def reply(*targets):
    return ("reply", "within", set(targets))


def exact(kind, *targets):
    return (kind, "exact", set(targets))


CASES = [
    {
        "name": "times の連投と、返信ボタンを使わない反応",
        "title": "times-メンバーA",
        "messages": [
            ("A", "08:10", "今日の課題やっと終わった", None, NEW, "new"),
            ("A", "08:10", "レポート3000字とか正気じゃない", None, [cont("m1")], "continuation"),
            ("A", "08:11", "しかも締切明日の朝9時", None, [cont("m2", "m1")], "continuation"),
            ("B", "08:20", "おつかれ〜", None, [reply("m1", "m2", "m3")], "implicit"),
            ("B", "08:20", "3000字はきついね", None, [reply("m2"), cont("m4")], "implicit"),
            ("A", "08:25", "ほんとそれ", None, [reply("m5", "m4")], "short_word"),
            ("A", "08:40", "てか今日の学食カレーらしい", None, NEW, "new"),
            ("C", "08:41", "まじ？行くわ", "m7", [reply("m7")], "explicit"),
            ("A", "12:30", "カレー売り切れてた", None, [reply("m7", "m8")], "self_reply"),
            ("C", "12:31", "草", None, [reply("m9")], "short_word"),
        ],
    },
    {
        "name": "2つの話が入り混じる",
        "title": "雑談",
        "messages": [
            ("A", "20:00", "誰かPythonでCSV読むときの文字化けの直し方知ってる？", None, NEW, "new"),
            ("B", "20:01", "明日の勉強会って何時からだっけ", None, NEW, "new"),
            ("C", "20:02", "encoding='cp932' つけてみて", None, [reply("m1")], "interleaved"),
            ("D", "20:02", "19時からだよ", None, [reply("m2")], "interleaved"),
            ("A", "20:03", "おおいけた！ありがとう", None, [reply("m3")], "interleaved"),
            ("B", "20:03", "ありがと", None, [reply("m4")], "interleaved"),
            ("C", "20:04", "Excelで保存したやつはだいたいそれ", None, [cont("m3"), reply("m5"), reply("m3", "m5")], "interleaved"),
            ("B", "20:05", "場所はいつもの部屋？", None, [reply("m4", "m2"), cont("m6")], "interleaved"),
            ("D", "20:06", "そう、301", None, [reply("m8")], "interleaved"),
        ],
    },
    {
        "name": "時間がたってからの返事",
        "title": "雑談",
        "messages": [
            ("A", "13:00", "来週の土曜、みんなでボドゲ会やらない？", None, NEW, "new"),
            ("B", "13:05", "いいね", None, [reply("m1")], "implicit"),
            ("C", "13:10", "そういえば新しいイヤホン買った", None, NEW, "new"),
            ("D", "13:11", "どこの？", None, [reply("m3")], "implicit"),
            ("C", "13:12", "ソニーのやつ、ノイキャンすごい", None, [reply("m4")], "implicit"),
            ("D", "13:13", "いいなー", None, [reply("m5")], "short_word"),
            ("E", "13:40", "土曜なら行ける！", None, [reply("m1")], "late"),
            ("E", "13:40", "午後からなら", None, [cont("m7")], "continuation"),
            ("A", "13:45", "了解！午後からにしよう", "m7", [reply("m7", "m8")], "explicit"),
            ("C", "13:50", "ボドゲ何やる？", None, [reply("m1", "m9")], "late"),
        ],
    },
    {
        "name": "自分の投稿への補足",
        "title": "times-メンバーB",
        "messages": [
            ("B", "22:00", "絵の練習はじめて今日で30日目", None, NEW, "new"),
            ("B", "22:01", "最初の頃と比べるとだいぶマシになった気がする", None, [cont("m1")], "continuation"),
            ("A", "22:15", "継続すごい", None, [reply("m1", "m2")], "implicit"),
            ("C", "22:20", "30日はえらい", None, [reply("m1")], "implicit"),
            ("B", "22:30", "ありがとう〜", None, [reply("m3", "m4")], "implicit"),
            ("B", "23:50", "さっきの補足だけど、毎日15分だけって決めてるのが続くコツかも", None, [reply("m1", "m2")], "self_reply"),
            ("A", "23:52", "15分ならできそう、真似しよ", None, [reply("m6")], "implicit"),
            ("B", "23:55", "ぜひ", None, [reply("m7")], "short_word"),
        ],
    },
    {
        "name": "短い反応と、話の割り込み",
        "title": "雑談",
        "messages": [
            ("A", "21:00", "今日の試合見た？延長で逆転は熱すぎる", None, NEW, "new"),
            ("B", "21:00", "見た！！", None, [reply("m1")], "short_word"),
            ("C", "21:01", "見てない、ネタバレやめてw", None, [reply("m1")], "implicit"),
            ("B", "21:01", "最後のゴールやばかった", None, [cont("m2"), reply("m1")], "continuation"),
            ("A", "21:02", "それな", None, [reply("m4", "m2")], "short_word"),
            ("C", "21:02", "だからネタバレw", None, [reply("m4", "m5")], "implicit"),
            ("D", "21:10", "明日の朝雨らしいよ", None, NEW, "new"),
            ("A", "21:11", "傘持ってかなきゃ", None, [reply("m7")], "implicit"),
            ("B", "21:12", "ごめんC", None, [reply("m6", "m3")], "late"),
            ("C", "21:12", "許す", None, [reply("m9")], "short_word"),
        ],
    },
    {
        "name": "1つの文を分けて書く",
        "title": "雑談",
        "messages": [
            ("A", "10:00", "あのさ", None, NEW, "new"),
            ("A", "10:00", "来月の", None, [cont("m1")], "continuation"),
            ("A", "10:00", "合宿の宿、もう予約した人いる？", None, [cont("m2", "m1")], "continuation"),
            ("B", "10:05", "まだー", None, [reply("m1", "m2", "m3")], "short_word"),
            ("C", "10:06", "俺も", None, [reply("m1", "m2", "m3", "m4")], "short_word"),
            ("A", "10:10", "じゃあ俺がまとめて予約するわ", None, [reply("m1", "m2", "m3", "m4", "m5")], "self_reply"),
            ("A", "10:10", "人数分かったら教えて", None, [cont("m6")], "continuation"),
            ("B", "10:12", "了解", None, [reply("m6", "m7")], "short_word"),
        ],
    },
    {
        "name": "同じ人の別々のつぶやき",
        "title": "times-メンバーD",
        "messages": [
            ("D", "07:30", "朝から電車遅延", None, NEW, "new"),
            ("D", "12:10", "昼ごはんラーメンにした", None, NEW, "separate_post"),
            ("D", "12:11", "替え玉までいった", None, [cont("m2")], "continuation"),
            ("A", "12:30", "ラーメンいいな", None, [reply("m2", "m3")], "implicit"),
            ("D", "18:00", "電車、帰りも止まってるんだが", None, [reply("m1")], "self_reply"),
            ("B", "18:05", "災難すぎる", None, [reply("m5", "m1")], "implicit"),
            ("D", "18:06", "つらい", None, [reply("m6")], "short_word"),
        ],
    },
    {
        "name": "返信ボタンと、ボタンなしの混在",
        "title": "雑談",
        "messages": [
            ("A", "19:00", "このあとゲームする人いる？", None, NEW, "new"),
            ("B", "19:02", "やるー", "m1", [reply("m1")], "explicit"),
            ("C", "19:03", "今日の数学の宿題むずくない？", None, NEW, "new"),
            ("D", "19:03", "やる", None, [reply("m1")], "implicit"),
            ("A", "19:04", "じゃあ8時からで", None, [reply("m2", "m4"), reply("m1", "m2", "m4")], "self_reply"),
            ("E", "19:05", "問3だけわからん", None, [reply("m3")], "interleaved"),
            ("C", "19:05", "それ", "m6", [reply("m6")], "explicit"),
            ("B", "19:06", "おけ", None, [reply("m5")], "short_word"),
            ("E", "19:07", "誰か解けた人いない？", None, [cont("m6"), reply("m3", "m6", "m7")], "continuation"),
        ],
    },
]
