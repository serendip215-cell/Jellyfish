"""角色参考音色样本存储与查询服务（用于 Qwen3-TTS 克隆配音与 InfiniteTalk 对口型）。"""

from __future__ import annotations

import mimetypes
import uuid
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS character_voices (
    character_id VARCHAR(64) PRIMARY KEY,
    storage_key VARCHAR(512) NOT NULL,
    filename VARCHAR(255) NOT NULL,
    content_type VARCHAR(128) NOT NULL DEFAULT 'audio/wav',
    ref_text TEXT NOT NULL,
    updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


async def ensure_character_voices_table(db: AsyncSession) -> None:
    await db.execute(text(_CREATE_TABLE_SQL))


async def get_character_voice(db: AsyncSession, character_id: str) -> dict[str, Any] | None:
    await ensure_character_voices_table(db)
    row = (
        await db.execute(
            text(
                "SELECT character_id, storage_key, filename, content_type, ref_text, updated_at "
                "FROM character_voices WHERE character_id = :cid"
            ),
            {"cid": character_id},
        )
    ).mappings().first()
    if not row:
        return None
    return {
        "character_id": row["character_id"],
        "storage_key": row["storage_key"],
        "filename": row["filename"],
        "content_type": row["content_type"],
        "ref_text": row["ref_text"] or "",
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


async def save_character_voice(
    db: AsyncSession,
    character_id: str,
    *,
    raw_bytes: bytes,
    filename: str,
    content_type: str | None = None,
    ref_text: str = "",
) -> dict[str, Any]:
    await ensure_character_voices_table(db)
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in filename else "wav")[:10]
    mime = content_type or mimetypes.guess_type(filename)[0] or "audio/wav"
    storage_key = f"character-voices/{character_id}/{uuid.uuid4().hex[:12]}.{ext}"
    await storage.storage_backend.upload_file(key=storage_key, data=BytesIO(raw_bytes), content_type=mime)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.execute(
        text(
            "INSERT INTO character_voices (character_id, storage_key, filename, content_type, ref_text, updated_at) "
            "VALUES (:cid, :skey, :fname, :ctype, :rtext, :now) "
            "ON DUPLICATE KEY UPDATE storage_key = :skey, filename = :fname, content_type = :ctype, "
            "ref_text = :rtext, updated_at = :now"
        ),
        {
            "cid": character_id,
            "skey": storage_key,
            "fname": filename[:255],
            "ctype": mime[:128],
            "rtext": (ref_text or "").strip(),
            "now": now,
        },
    )
    await db.commit()
    return {
        "character_id": character_id,
        "storage_key": storage_key,
        "filename": filename[:255],
        "content_type": mime[:128],
        "ref_text": (ref_text or "").strip(),
        "updated_at": now.isoformat(),
    }


async def update_character_voice_text(db: AsyncSession, character_id: str, ref_text: str) -> dict[str, Any] | None:
    await ensure_character_voices_table(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.execute(
        text("UPDATE character_voices SET ref_text = :rtext, updated_at = :now WHERE character_id = :cid"),
        {"cid": character_id, "rtext": (ref_text or "").strip(), "now": now},
    )
    await db.commit()
    return await get_character_voice(db, character_id)


async def delete_character_voice(db: AsyncSession, character_id: str) -> None:
    await ensure_character_voices_table(db)
    await db.execute(text("DELETE FROM character_voices WHERE character_id = :cid"), {"cid": character_id})
    await db.commit()


async def list_project_character_voices(db: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """返回指定项目内所有已上传参考音色的角色列表（含名称与音频 key）。"""
    await ensure_character_voices_table(db)
    rows = (
        await db.execute(
            text(
                "SELECT c.id AS character_id, c.name AS name, v.storage_key, v.filename, v.content_type, v.ref_text "
                "FROM characters c "
                "JOIN character_voices v ON v.character_id = c.id "
                "WHERE c.project_id = :pid"
            ),
            {"pid": project_id},
        )
    ).mappings().all()
    return [dict(r) for r in rows]


def extract_shot_dialogue_and_speaker(  # pylint: disable=too-many-return-statements
    prompt: str,
    character_voices: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """从视频提示词中提取台词正文并匹配已配置音色的说话角色。"""
    import re

    if not prompt or not character_voices:
        return None
    body = prompt
    if "模型正文 · 补充说明" in body:
        body = body.split("模型正文 · 补充说明", 1)[1]
    body = re.split(r"\n\s*对象[：:]|\n\s*[^\n=]+=\s*image\s*\d+", body, maxsplit=1)[0]
    quotes = list(re.finditer(r"[“\"]([^”\"\n]{2,300})[”\"]", body))
    if not quotes:
        return None
    voices_by_name = {
        name: voice for voice in character_voices
        if (name := (voice.get("name") or "").strip())
    }
    if not voices_by_name:
        return None

    def speaker_in(text: str) -> str | None:
        best_name, best_pos = None, -1
        for name in voices_by_name:
            pos = text.rfind(name)
            if pos > best_pos:
                best_name, best_pos = name, pos
        return best_name

    matched: list[tuple[str, str | None]] = []
    last_speaker: str | None = None
    previous_end = 0
    for quote in quotes:
        raw_segment = body[previous_end:quote.start()]
        before_short = body[max(0, quote.start() - 12):quote.start()]
        speaker = speaker_in(raw_segment) or last_speaker
        previous_end = quote.end()
        if speaker:
            last_speaker = speaker
        text = quote.group(1).strip()
        if not text:
            continue
        # Skip directorial notes that re-quote a phrase already contained in an earlier line
        # (e.g. 到句尾“丢人现眼”收成最后通牒).
        norm = re.sub(r"[，。！？、；：…,.!?;:\s]+", "", text)
        if matched and norm and any(norm in re.sub(r"[，。！？、；：…,.!?;:\s]+", "", prev) for prev, _ in matched):
            continue
        if matched and re.search(r"(?:句尾|句中|说到|落到|落在|停在|强调|重读|咬住)\s*$", before_short):
            continue
        matched.append((text, speaker))
    if not matched:
        return None
    speakers = list(dict.fromkeys(speaker for _, speaker in matched if speaker))
    if len(speakers) > 1:
        raise ValueError(
            f"镜头包含多个说话人的台词（{'、'.join(speakers)}），请拆分为单人台词镜头后再使用对口型配音"
        )
    if not speakers:
        fallback = next((name for name in voices_by_name if name in body), None)
        if fallback is None:
            return None
        speakers = [fallback]
    dialogue_text = " ".join(text for text, _ in matched).strip()
    if not dialogue_text:
        return None
    return dialogue_text, voices_by_name[speakers[0]]


async def attach_character_voice_clone(sessions, project_id: str, video_input):
    """若当前镜头包含台词且说话角色已上传音色样本，自动附带 voice_clone 供 ComfyUI 自动克隆配音+对口型。"""
    import base64

    if getattr(video_input, "reference_audio", None) or getattr(video_input, "voice_clone", None):
        return video_input
    async with sessions() as db:
        voices = await list_project_character_voices(db, project_id)
    matched = extract_shot_dialogue_and_speaker(video_input.prompt or "", voices)
    if not matched:
        return video_input
    dialogue_text, voice = matched
    raw_bytes = await storage.storage_backend.download_file(key=voice["storage_key"])
    mime = voice.get("content_type") or "audio/wav"
    data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
    return video_input.model_copy(
        update={
            "voice_clone": {
                "ref_audio_data_url": data_url,
                "ref_filename": voice.get("filename") or "voice.wav",
                "ref_text": voice.get("ref_text") or "",
                "dialogue_text": dialogue_text,
                "speaker_name": voice.get("name") or "",
            }
        }
    )
