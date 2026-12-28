"""角色参考音色样本上传、试听与删除接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage
from app.dependencies import get_db
from app.models.studio_assets import Character
from app.schemas.common import ApiResponse, empty_response, success_response
from app.services.studio.character_voice import (
    delete_character_voice,
    get_character_voice,
    save_character_voice,
    update_character_voice_text,
)

router = APIRouter()

_MAX_AUDIO_BYTES = 25 * 1024 * 1024


@router.get("/characters/{character_id}/voice", response_model=ApiResponse[dict | None])
async def read_character_voice(character_id: str, db: AsyncSession = Depends(get_db, scope="function")):
    data = await get_character_voice(db, character_id)
    return success_response(data)


@router.post("/characters/{character_id}/voice", response_model=ApiResponse[dict])
async def upload_character_voice(
    character_id: str,
    file: UploadFile | None = File(None),
    ref_text: str = Form(""),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    character = await db.get(Character, character_id)
    if character is None:
        raise HTTPException(status_code=404, detail="角色不存在")
    if file is None:
        updated = await update_character_voice_text(db, character_id, ref_text)
        if updated is None:
            raise HTTPException(status_code=400, detail="请先上传音频样本")
        return success_response(updated)
    raw = await file.read()
    if not raw or len(raw) > _MAX_AUDIO_BYTES:
        raise HTTPException(status_code=400, detail="音频文件不能为空且需小于 25MB")
    saved = await save_character_voice(
        db,
        character_id,
        raw_bytes=raw,
        filename=file.filename or "voice_sample.wav",
        content_type=file.content_type,
        ref_text=ref_text,
    )
    return success_response(saved)


@router.get("/characters/{character_id}/voice/audio")
async def stream_character_voice(character_id: str, db: AsyncSession = Depends(get_db, scope="function")):
    voice = await get_character_voice(db, character_id)
    if not voice:
        raise HTTPException(status_code=404, detail="该角色尚未上传音色样本")
    raw = await storage.storage_backend.download_file(key=voice["storage_key"])
    return Response(content=raw, media_type=voice.get("content_type") or "audio/wav")


@router.delete("/characters/{character_id}/voice", response_model=ApiResponse[None])
async def remove_character_voice(character_id: str, db: AsyncSession = Depends(get_db, scope="function")):
    await delete_character_voice(db, character_id)
    return empty_response()
