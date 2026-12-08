"""会話の「場面」：空気・話題・出来事（Neptalyst の ADR 0008。Neplector では ADR 0006）。

AI には、決まった語彙の中から選ばせる。話題の名前だけは自由（具体的な一語）。
語彙に無い答えは捨てる（判定の根拠の検証と同じ考え方）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .transcript import Transcript

# 空気：その会話のまとまりの雰囲気（5つから1つ）
MOODS = {
    "lively": "にぎやか（冗談や笑いが続く）",
    "calm": "おだやか（ゆるい雑談）",
    "earnest": "熱心（議論、相談、作業の話）",
    "mellow": "しっとり（落ち着いた、しみじみした話）",
    "busy": "いそがしい（短いやり取り、予定や連絡の話）",
}

# 出来事：あれば選ぶ
EVENTS = {
    "project_started": "企画が決まった・始まった",
    "celebration": "誰かを祝った（誕生日、合格など）",
    "welcome": "新しい人を歓迎した",
}

MAX_TOPICS = 3
MAX_TOPIC_NAME = 16


@dataclass(frozen=True)
class TopicMention:
    name: str
    evidence: tuple[str, ...]  # 実際のメッセージ ID


@dataclass(frozen=True)
class EventMention:
    kind: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Scene:
    """1つの会話のまとまり（Transcript）の場面。"""

    mood: str | None
    message_ids: tuple[str, ...]  # このまとまりの、実際のメッセージ ID（空気の重みを、期間で数えるため）
    topics: tuple[TopicMention, ...]
    events: tuple[EventMention, ...]


def _valid_ids(raw: Any, transcript: Transcript) -> tuple[str, ...]:
    """発言の番号（m1 など）のうち、実在するものを、実際のメッセージ ID にして返す（重複は除く）。"""
    if not isinstance(raw, list):
        return ()
    ids: list[str] = []
    for local_id in raw:
        actual = transcript.local_to_message.get(local_id) if isinstance(local_id, str) else None
        if actual is not None and actual not in ids:
            ids.append(actual)
    return tuple(ids)


def parse_scene(data: Any, transcript: Transcript) -> Scene:
    """AI の返答の "scene" を読む。形がおかしくても例外にせず、読めた部分だけを使う。"""
    message_ids = tuple(transcript.local_to_message.values())
    if not isinstance(data, dict):
        return Scene(None, message_ids, (), ())

    mood = data.get("mood")
    mood = mood if isinstance(mood, str) and mood in MOODS else None

    topics: list[TopicMention] = []
    for item in data.get("topics") if isinstance(data.get("topics"), list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        name = item["name"].strip()
        if not name or len(name) > MAX_TOPIC_NAME or any(t.name == name for t in topics):
            continue
        evidence = _valid_ids(item.get("evidence"), transcript)
        if evidence:
            topics.append(TopicMention(name, evidence))
        if len(topics) == MAX_TOPICS:
            break

    events: list[EventMention] = []
    for item in data.get("events") if isinstance(data.get("events"), list) else []:
        if not isinstance(item, dict) or item.get("kind") not in EVENTS:
            continue
        evidence = _valid_ids(item.get("evidence"), transcript)
        if evidence:
            events.append(EventMention(item["kind"], evidence))

    return Scene(mood, message_ids, tuple(topics), tuple(events))


def limit_scene(scene: Scene, keep: Callable[[str], bool]) -> Scene:
    """場面を、keep(発言ID) が真の発言だけに絞る。根拠が残らない話題・出来事は捨てる。
    判定の期間より前の文脈の発言は、AI が読むためだけに渡している。場面に残すと「最後に読んだ場面」が文脈の発言を
    持っていき、過去の週の数が後から書き換わるので、保存する前に期間の中だけにする（ADR 0039）。"""
    return Scene(
        scene.mood,
        tuple(i for i in scene.message_ids if keep(i)),
        tuple(TopicMention(t.name, ids) for t in scene.topics if (ids := tuple(i for i in t.evidence if keep(i)))),
        tuple(EventMention(e.kind, ids) for e in scene.events if (ids := tuple(i for i in e.evidence if keep(i)))),
    )


