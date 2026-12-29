"""角色配音台词提取单测。"""

from __future__ import annotations

import pytest

from app.services.studio.character_voice import extract_shot_dialogue_and_speaker

VOICES = [
    {"character_id": "c1", "name": "高阳", "storage_key": "k1"},
    {"character_id": "c2", "name": "高峰", "storage_key": "k2"},
]


def test_single_speaker_multiple_quotes_keeps_all_lines() -> None:
    prompt = "高峰气得发抖，抬手指着墙头怒吼：“陛下圣旨你也敢接！”顿了顿又吼：“今日打断你的狗腿！”"
    dialogue, voice = extract_shot_dialogue_and_speaker(prompt, VOICES)
    assert voice["name"] == "高峰"
    assert dialogue == "陛下圣旨你也敢接！ 今日打断你的狗腿！"


def test_unnamed_followup_quote_inherits_previous_speaker() -> None:
    prompt = "高阳冷笑一声：“你又算什么东西！”随即扬起下巴：“有本事上来。”"
    dialogue, voice = extract_shot_dialogue_and_speaker(prompt, VOICES)
    assert voice["name"] == "高阳"
    assert dialogue == "你又算什么东西！ 有本事上来。"


def test_multiple_speakers_are_rejected_with_actionable_message() -> None:
    prompt = "高阳在墙头骂道：“老毕登，你再敢满嘴喷粪！”高峰在院中暴怒大吼：“取长梯和大刀来！”"
    with pytest.raises(ValueError, match="多个说话人"):
        extract_shot_dialogue_and_speaker(prompt, VOICES)


def test_no_quotes_returns_none() -> None:
    assert extract_shot_dialogue_and_speaker("高阳趴在墙头，院中一片寂静。", VOICES) is None
