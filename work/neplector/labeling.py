"""AI の読み取りの返事を確かめて、発言ごとの印（Label）と場面（Scene）にする（ADR 0010）。確かめられないものは捨てる。"""

from __future__ import annotations

import json
import re
from typing import Callable, Sequence

from .labeling_prompt import build_prompt
from .reading import LABELS, Label, TARGETS
from .scene import Scene, limit_scene, parse_scene
from .transcript import Transcript

_CODE_BLOCK_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n?\s*```\s*$", re.DOTALL)


class LabelResponseError(Exception):
    """AI の返事が決まった形でないとき（JSON として読めない、labels が配列でない）。"""


def _clean_reason(reason: object, transcript: Transcript) -> str:
    if not isinstance(reason, str):
        return ""
    text = reason.strip()
    pseudonyms = transcript.pseudonym_to_user
    if pseudonyms:
        pattern = re.compile("|".join(re.escape(p) for p in sorted(pseudonyms, key=len, reverse=True)))
        text = pattern.sub(lambda m: "{user:" + pseudonyms[m.group(0)] + "}", text)
    if len(text) > 200:
        text = text[:200]
    return text


def parse_labels(data: dict, transcript: Transcript, readable: set[str] | None = None) -> list[Label]:
    labels: list[Label] = []
    seen: set[tuple[str, str]] = set()
    for item in data["labels"]:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        if not isinstance(label, str) or label not in LABELS:
            continue
        message = item.get("message")
        if not isinstance(message, str) or message not in transcript.local_to_message:
            continue
        message_id = transcript.local_to_message[message]
        if readable is not None and message_id not in readable:
            continue
        if (message_id, label) in seen:
            continue

        target_user_id: str | None = None
        target_message_id: str | None = None
        author = transcript.local_to_author[message]
        kind = TARGETS.get(label)

        if kind in ("member", "member_optional"):
            target_member = item.get("target_member")
            if isinstance(target_member, str) and target_member in transcript.pseudonym_to_user:
                user_id = transcript.pseudonym_to_user[target_member]
                if user_id != author:
                    target_user_id = user_id
                elif kind == "member":
                    continue
            elif kind == "member":
                continue
        elif kind in ("message", "message_optional"):
            target_message = item.get("target_message")
            if isinstance(target_message, str) and target_message in transcript.local_to_message:
                if transcript.local_to_author[target_message] != author:
                    target_message_id = transcript.local_to_message[target_message]
                elif kind == "message":
                    continue
            elif kind == "message":
                continue

        seen.add((message_id, label))
        labels.append(
            Label(
                message_id=message_id,
                label=label,
                target_user_id=target_user_id,
                target_message_id=target_message_id,
                reason=_clean_reason(item.get("reason"), transcript),
            )
        )
    return labels


def parse_response(response: str, transcript: Transcript, readable: set[str] | None = None) -> tuple[list[Label], Scene]:
    match = _CODE_BLOCK_RE.match(response)
    text = match.group(1) if match else response
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        raise LabelResponseError(f"JSON として読めませんでした: {response!r}")
    if not isinstance(data, dict) or not isinstance(data.get("labels"), list):
        raise LabelResponseError(f"'labels' が配列ではありません: {response!r}")
    labels = parse_labels(data, transcript, readable)
    scene = parse_scene({"topics": data.get("topics")}, transcript)
    if readable is not None:
        scene = limit_scene(scene, lambda message_id: message_id in readable)
    return labels, scene


def analyze_transcripts(
    transcripts: Sequence[Transcript],
    llm: Callable[[str], str],
    known_topics: tuple[str, ...] = (),
    readable: set[str] | None = None,
) -> tuple[list[tuple[list[Label], Scene]], int]:
    results: list[tuple[list[Label], Scene]] = []
    failures = 0
    known = list(known_topics)
    for transcript in transcripts:
        if readable is not None:
            numbers = [
                int(local_id[1:])
                for local_id, message_id in transcript.local_to_message.items()
                if message_id in readable
            ]
            if not numbers:
                continue
            first_message = "m" + str(min(numbers))
        else:
            first_message = None
        prompt = build_prompt(transcript, tuple(known), first_message)
        for _ in range(2):
            try:
                labels, scene = parse_response(llm(prompt), transcript, readable)
            except LabelResponseError:
                continue
            results.append((labels, scene))
            known.extend(t.name for t in scene.topics if t.name not in known)
            break
        else:
            failures += 1
    return results, failures
