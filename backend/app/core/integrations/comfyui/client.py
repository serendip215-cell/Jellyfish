"""ComfyUI 原生 HTTP 协议客户端（直连 ComfyUI 服务器，无需 OpenAI 桥接）。"""

from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import random
import re
import subprocess
import tempfile
import uuid
import wave
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.contracts.provider_media import MediaResult, PollObservation, ProviderImageInput, ProviderVideoInput
from app.core.integrations.comfyui.catalog import WORKFLOWS_DIR, load_workflow_registry

COMFYUI_TALK_MODEL = "comfyui/wan22-talk"

_RATIO_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (720, 1280),
    "16:9": (1280, 720),
    "1:1": (1024, 1024),
    "3:4": (768, 1024),
    "4:3": (1024, 768),
    "21:9": (1344, 576),
}

_RESOLUTION_SHORT_SIDES: dict[str, int] = {"480p": 480, "720p": 720, "1080p": 1080}


def _decode_data_url_or_b64(value: str) -> tuple[bytes, str]:
    raw = value.strip()
    mime = "image/png"
    if raw.startswith("data:") and "," in raw:
        header, payload = raw.split(",", 1)
        mime = header[5:].split(";")[0] or mime
        return base64.b64decode(payload), mime
    return base64.b64decode(raw), mime


def _ext_from_mime(mime: str, fallback: str = ".png") -> str:
    mapping = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/mpeg": ".mp3",
        "audio/mp3": ".mp3",
        "audio/flac": ".flac",
        "audio/mp4": ".m4a",
    }
    return mapping.get(mime.lower(), fallback)


def probe_audio_duration_seconds(raw_bytes: bytes, ext: str = ".wav") -> float | None:
    """优先解析 WAV 头或调用 ffprobe 获取精确音频时长（秒）。"""
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
                rate = wf.getframerate()
                if rate > 0:
                    return wf.getnframes() / float(rate)
        except Exception:
            pass
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=True) as tmp:
            tmp.write(raw_bytes)
            tmp.flush()
            res = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", tmp.name],
                capture_output=True, text=True, timeout=10, check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return float(res.stdout.strip())
    except Exception:
        pass
    return None


def seconds_to_wan_frames(seconds: float, fps: int = 16) -> int:
    """将秒数换算为满足 Wan 2.2 / InfiniteTalk 4n+1 规律的帧数。"""
    raw = max(17, int(round(seconds * fps)))
    aligned = ((raw - 1) // 4) * 4 + 1
    return max(17, aligned)


def frames_covering_seconds(seconds: float, fps: int = 16) -> int:
    """返回不短于请求时长的 4n+1 帧数（向上取整），避免成片被截短。"""
    raw = max(1, int(round(seconds * fps + 0.4999)))
    return ((raw - 1 + 3) // 4) * 4 + 1


def pad_wav_with_silence(raw_bytes: bytes, target_seconds: float) -> bytes | None:
    """把 WAV 尾部补静音到目标时长；非 WAV 或缺字段时返回 None。"""
    if raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
        return None
    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as reader:
            params = reader.getparams()
            frames = reader.readframes(reader.getnframes())
            rate = reader.getframerate()
    except (wave.Error, EOFError):
        return None
    if rate <= 0:
        return None
    current_seconds = len(frames) / (rate * max(1, params.nchannels) * max(1, params.sampwidth))
    extra_frames = int(round((target_seconds - current_seconds) * rate))
    if extra_frames <= 0:
        return raw_bytes
    silence = b"\x00" * (extra_frames * max(1, params.nchannels) * max(1, params.sampwidth))
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams(params)  # pylint: disable=no-member
        writer.writeframes(frames + silence)  # pylint: disable=no-member
    return output.getvalue()


def resolve_workflow_spec(model_name: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """按模型名查找对应工作流模板与元信息。"""
    target = (model_name or "").strip()
    registry = load_workflow_registry()
    spec = next((item for item in registry if item.get("name") == target), None)
    if spec is None:
        raise ValueError(f"ComfyUI 工作流未注册：{target}（请检查 backend/workflows/registry.json）")
    wf_file = WORKFLOWS_DIR / str(spec.get("workflow_file") or "")
    if not wf_file.exists():
        raise ValueError(f"ComfyUI 工作流文件不存在：{wf_file.name}")
    workflow = json.loads(wf_file.read_text(encoding="utf-8"))
    return spec, workflow


def _resolve_dimensions(ratio: str | None, size: str | None) -> tuple[int, int]:
    if size and "x" in size.lower():
        parts = size.lower().split("x", 1)
        if parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1])
    base_width, base_height = _RATIO_DIMENSIONS.get(ratio or "9:16", (720, 1280))
    short_side = _RESOLUTION_SHORT_SIDES.get((size or "").strip().lower())
    if short_side is None:
        return base_width, base_height
    if short_side == 480 and (ratio or "9:16") == "9:16":
        return 480, 832
    scale = short_side / min(base_width, base_height)
    width = max(16, int(round(base_width * scale / 16)) * 16)
    height = max(16, int(round(base_height * scale / 16)) * 16)
    return width, height


def _substitute(node: Any, values: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        return {k: _substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [_substitute(item, values) for item in node]
    if isinstance(node, str):
        if node in values:
            return values[node]
        result = node
        for key, val in values.items():
            if key in result:
                result = result.replace(key, str(val))
        return result
    return node


def auth_headers(api_key: str | None) -> dict[str, str]:
    key = (api_key or "").strip()
    if not key or key.lower() in {"none", "empty", "comfyui"}:
        return {}
    return {"Authorization": f"Bearer {key}"}


async def upload_media(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    raw_bytes: bytes,
    filename: str,
    mime: str,
) -> str:
    """上传图片或音频到 ComfyUI /upload/image 接口并返回远端文件名。"""
    url = f"{base_url.rstrip('/')}/upload/image"
    files = {"image": (filename, raw_bytes, mime)}
    data = {"overwrite": "true"}
    resp = await client.post(url, files=files, data=data, headers=headers)
    resp.raise_for_status()
    payload = resp.json()
    name = payload.get("name")
    subfolder = payload.get("subfolder") or ""
    if not name:
        raise ValueError("ComfyUI 上传文件未返回文件名")
    return f"{subfolder}/{name}".lstrip("/") if subfolder else str(name)


async def _upload_url_or_b64(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    value: str,
    prefix: str,
    fallback_ext: str,
) -> tuple[str, bytes]:
    raw_val = value.strip()
    if raw_val.startswith("http://") or raw_val.startswith("https://"):
        r = await client.get(raw_val)
        r.raise_for_status()
        raw_bytes = r.content
        mime = r.headers.get("content-type", "").split(";")[0].strip() or "application/octet-stream"
    else:
        raw_bytes, mime = _decode_data_url_or_b64(raw_val)
    ext = _ext_from_mime(mime, fallback_ext)
    filename = f"jellyfish_{prefix}_{uuid.uuid4().hex[:10]}{ext}"
    remote_name = await upload_media(client, base_url, headers, raw_bytes, filename, mime)
    return remote_name, raw_bytes


def _clean_comfyui_prompt(
    raw_prompt: str,
    *,
    is_image: bool,
    ref_count: int = 0,
    is_silent_video: bool = False,
) -> str:
    """Strip Jellyfish internal design/UUID metadata and format a clean visual prompt for ComfyUI."""
    text = (raw_prompt or "").strip()
    if not text:
        return ""
    slot_lines = re.findall(r"([^\n=]+?)\s*=\s*image\s*(\d+)", text)
    if "模型正文 · 补充说明" in text:
        text = text.split("模型正文 · 补充说明", 1)[1].strip()
    elif text.startswith("导演设计 · 主要依据"):
        text = re.sub(r"^导演设计 · 主要依据[\s\S]*?(?=\n\n)", "", text).strip()
    text = re.split(r"\n\s*对象[：:]|\n\s*[^\n=]+=\s*image\s*\d+", text, maxsplit=1)[0].strip()
    text = re.sub(r"[（(][0-9a-f]{24,36}[^）)]*[）)]", "", text).strip()
    if is_image:
        text = re.sub(r"[。；\s]*(?:声音|音效|配音|对白声音)[：:].*$", "", text).strip()
        trimmed = re.split(r"[。；\s]*(?:随后|接着|然后|紧接着|结尾)[：:，,]?", text, maxsplit=1)[0].strip()
        if len(trimmed) >= 20:
            text = trimmed
        # Strip quoted dialogue, duration tags, redundant first-frame references, and video-only jargon
        text = re.sub(r'[“"][^”"]*[”"]', "", text)
        text = re.sub(r"(?:，\s*)?时长\s*\d+(?:\.\d+)?\s*秒[。，\s]*", "", text)
        text = re.sub(r"以[^，。；]{0,20}为首帧(?:参考|静态剧照)[，。；：\s]*(?:(?:严格)?保持[^。；]{0,60}一致[，。；：\s]*)?", "", text)
        text = re.sub(r"[^，。；]*?(?:开口|冷声|台词|吐字|语气|语速|连续长镜头|全程不推不摇不切|不推不摇|缓缓推近|推近幅度|全程不越轴)[^，。；]*[，。；]?", "", text)
        text = re.sub(r"[，,]{2,}", "，", text).strip()
        if ref_count >= 2:
            if slot_lines:
                mapping = "，".join(f"图{idx}是{label.strip()}" for label, idx in slot_lines[:ref_count])
                prefix = f"请综合融合所有参考图生成全新电影剧照（不要直接复制单张白底棚拍照）：{mapping}。将参考图中的人物自然放进参考场景环境中，保持五官、发型、服装与环境一致。"
            else:
                prefix = "请综合融合所有参考图生成全新电影剧照（不要直接复制单张白底棚拍照），将参考图中的人物自然放进参考场景环境中，保持人物五官、发型、服装与环境一致。"
            if "不要直接复制单张" not in text and not text.startswith("请综合融合参考图"):
                text = f"{prefix}\n{text}"
    elif is_silent_video:
        # Strip off-screen audio / shouting / no-dialogue clauses so I2V never makes silent subjects open their mouths.
        text = re.sub(r"[。；\s]*(?:声音|音效|配音|对白声音)[：:].*$", "", text).strip()
        text = re.sub(
            r"[^，。；]*?(?:画外[^，。；]{0,12}(?:声|吼|喊|叫|喝|音)|怒吼声|喊声|叫声|喝声|尾音|回声|环境声|声响|无对白|无台词|没有台词|粗重喘息|喘息声|音效|配音)[^，。；]*[，。；]?",
            "",
            text,
        )
        text = re.sub(r"[，,]{2,}", "，", text)
        text = re.sub(r"[。]{2,}", "。", text)
        text = re.sub(r"^[，。；、\s]+", "", text).strip()
        if text and "双唇紧抿" not in text:
            sep = "" if text.endswith(("。", "！", "？")) else "。"
            text = f"{text}{sep}人物双唇紧抿，沉默凝视。"
    return text.strip()


async def _free_comfyui_vram(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
) -> None:
    """Best-effort unload of previous ComfyUI models/cache before heavy video inference."""
    try:
        await client.post(
            f"{base_url.rstrip('/')}/free",
            json={"unload_models": True, "free_memory": True},
            headers=headers,
        )
    except Exception:  # pylint: disable=broad-exception-caught
        pass


async def synthesize_qwen3_tts(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str | None,
    *,
    ref_audio_data_url: str,
    ref_text: str,
    target_text: str,
    seed: int,
) -> tuple[str, bytes]:
    """调用 4090 ComfyUI 上的 Qwen3-TTS 音色复刻工作流，返回生成的 WAV 远端文件名与原始字节。"""
    headers = auth_headers(api_key)
    root = base_url.rstrip("/")
    wf_file = WORKFLOWS_DIR / "qwen3_tts.json"
    if not wf_file.exists():
        raise FileNotFoundError(f"缺少 Qwen3-TTS 工作流文件：{wf_file}")
    template = json.loads(wf_file.read_text(encoding="utf-8"))
    ref_remote_name, _ = await _upload_url_or_b64(client, base_url, headers, ref_audio_data_url, "voice_ref", ".wav")
    clean_ref_text = (ref_text or "").strip()
    values: dict[str, Any] = {
        "{{REF_AUDIO}}": ref_remote_name,
        "{{REF_TEXT}}": clean_ref_text,
        "{{TARGET_TEXT}}": target_text.strip(),
        "{{SEED}}": seed,
        "{{X_VECTOR_ONLY}}": not bool(clean_ref_text),
    }
    workflow = _substitute(copy.deepcopy(template), values)
    try:
        resp = await client.post(f"{root}/prompt", json={"prompt": workflow, "client_id": "jellyfish_tts"}, headers=headers)
        resp.raise_for_status()
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"无法连接到 ComfyUI 服务器（{root}）：请确认 4090 实例已开机、ComfyUI 已启动且 SSH 隧道已连通"
        ) from exc
    prompt_id = str((resp.json() or {}).get("prompt_id") or "").strip()
    if not prompt_id:
        raise RuntimeError("Qwen3-TTS 语音克隆提交未返回 prompt_id")

    # Poll /history/{prompt_id} up to 180s for the synthesized WAV file.
    for _ in range(90):
        await asyncio.sleep(2.0)
        hist = await client.get(f"{root}/history/{prompt_id}", headers=headers)
        hist.raise_for_status()
        entry = (hist.json() or {}).get(prompt_id)
        if not entry:
            continue
        status_info = entry.get("status") or {}
        if str(status_info.get("status_str") or "").lower() == "error":
            raise RuntimeError(f"Qwen3-TTS 语音克隆失败：{status_info.get('messages') or '未知错误'}")
        outputs = entry.get("outputs") or {}
        for node_out in outputs.values():
            if not isinstance(node_out, dict):
                continue
            for item in node_out.get("audio") or []:
                fname = item.get("filename")
                if not fname:
                    continue
                qs = urlencode({"filename": fname, "subfolder": item.get("subfolder") or "", "type": item.get("type") or "output"})
                dl = await client.get(f"{root}/view?{qs}", headers=headers)
                dl.raise_for_status()
                wav_bytes = dl.content
                uploaded_name = await upload_media(client, base_url, headers, wav_bytes, f"tts_{uuid.uuid4().hex[:10]}.wav", "audio/wav")
                return uploaded_name, wav_bytes
        if status_info.get("completed"):
            break
    raise RuntimeError("Qwen3-TTS 语音克隆超时或未生成音频文件")


async def submit_comfyui_prompt(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str | None,
    input_: ProviderImageInput | ProviderVideoInput,
) -> str:
    """上传素材、注入工作流参数并提交到 ComfyUI /prompt 队列，返回 prompt_id。"""
    headers = auth_headers(api_key)
    seed = int(input_.seed) if getattr(input_, "seed", None) is not None else random.randint(1, 2**31 - 1)
    is_image = isinstance(input_, ProviderImageInput)
    model_name = input_.model
    is_talk = not is_image and model_name == COMFYUI_TALK_MODEL

    spec, template = resolve_workflow_spec(model_name)
    fps = int(spec.get("fps") or 16)
    ref_count = len((input_.images or [])[:4]) if is_image else 0
    cleaned_prompt = _clean_comfyui_prompt(
        input_.prompt or "",
        is_image=is_image,
        ref_count=ref_count,
        is_silent_video=(not is_image and not is_talk),
    )

    values: dict[str, Any] = {
        "{{PROMPT}}": cleaned_prompt,
        "{{SEED}}": seed,
        "{{REF_IMAGE_1}}": "",
        "{{REF_IMAGE_2}}": "",
        "{{REF_IMAGE_3}}": "",
        "{{REF_IMAGE_4}}": "",
        "{{FIRST_FRAME}}": "",
        "{{LAST_FRAME}}": "",
        "{{AUDIO_FILE}}": "",
    }

    if isinstance(input_, ProviderImageInput):
        width, height = _resolve_dimensions(None, input_.size)
        values["{{WIDTH}}"] = width
        values["{{HEIGHT}}"] = height
        for idx, ref in enumerate((input_.images or [])[:4], 1):
            remote_name, _ = await _upload_url_or_b64(client, base_url, headers, ref.image_url, f"ref{idx}", ".png")
            values[f"{{{{REF_IMAGE_{idx}}}}}"] = remote_name
    else:
        width, height = _resolve_dimensions(input_.ratio, input_.resolution)
        values["{{WIDTH}}"] = width
        values["{{HEIGHT}}"] = height
        frames_ref = input_.frame_references
        if frames_ref and frames_ref.first_frame:
            remote_name, _ = await _upload_url_or_b64(client, base_url, headers, frames_ref.first_frame, "first", ".png")
            values["{{FIRST_FRAME}}"] = remote_name
            values["{{REF_IMAGE_1}}"] = remote_name
        if frames_ref and frames_ref.last_frame:
            remote_name, _ = await _upload_url_or_b64(client, base_url, headers, frames_ref.last_frame, "last", ".png")
            values["{{LAST_FRAME}}"] = remote_name
        duration_sec = max(1.0, float(input_.seconds or 5))
        if is_talk:
            ref_audio = getattr(input_, "reference_audio", None)
            voice_clone = getattr(input_, "voice_clone", None)
            audio_remote: str | None = None
            audio_bytes: bytes | None = None
            if voice_clone and not ref_audio:
                vc = voice_clone
                audio_remote, audio_bytes = await synthesize_qwen3_tts(
                    client,
                    base_url,
                    api_key,
                    ref_audio_data_url=vc["ref_audio_data_url"],
                    ref_text=vc.get("ref_text") or "",
                    target_text=vc["dialogue_text"],
                    seed=seed,
                )
            elif ref_audio:
                audio_remote, audio_bytes = await _upload_url_or_b64(client, base_url, headers, ref_audio, "audio", ".wav")
            else:
                raise ValueError(
                    "comfyui/wan22-talk 对口型工作流需要台词配音或参考音频：请为角色上传音色并写入台词，"
                    "或改用 comfyui/wan22-i2v 生成无对白动作镜头"
                )
            max_frames = frames_covering_seconds(duration_sec, fps=fps)
            max_audio_sec = max_frames / fps
            probed = probe_audio_duration_seconds(audio_bytes) if audio_bytes else None
            if probed is not None and probed > max_audio_sec + 0.1:
                raise ValueError(
                    f"台词配音时长 {probed:.1f} 秒，超过镜头时长 {duration_sec:g} 秒（可用 {max_audio_sec:.1f} 秒），"
                    "请拆短台词或加长镜头"
                )
            # Tighten shot duration to actual speech + 0.4s breathing room (capped at requested duration)
            # to avoid awkward silent freezing after dialogue ends.
            effective_sec = min(duration_sec, max(1.5, probed + 0.4)) if probed is not None else duration_sec
            frames = frames_covering_seconds(effective_sec, fps=fps)
            target_audio_sec = frames / fps
            if audio_bytes is not None:
                padded = pad_wav_with_silence(audio_bytes, target_audio_sec)
                if padded is not None and padded != audio_bytes:
                    audio_remote = await upload_media(
                        client, base_url, headers, padded, f"dialogue_{uuid.uuid4().hex[:10]}.wav", "audio/wav",
                    )
            values["{{AUDIO_FILE}}"] = audio_remote or ""
            values["{{SECONDS}}"] = round(target_audio_sec, 2)
            values["{{FRAMES}}"] = frames
        else:
            values["{{SECONDS}}"] = round(duration_sec, 2)
            values["{{FRAMES}}"] = seconds_to_wan_frames(duration_sec, fps=fps)
        # Unload any prior Qwen-Edit / Qwen3-TTS weights from GPU VRAM before Wan2.2 / InfiniteTalk.
        await _free_comfyui_vram(client, base_url, headers)

    workflow = _substitute(copy.deepcopy(template), values)
    # Remove unused optional LoadImage / LoadAudio nodes whose file placeholder stayed empty
    empty_loaders = {
        nid for nid, node in list(workflow.items())
        if isinstance(node, dict)
        and node.get("class_type") in {"LoadImage", "LoadAudio"}
        and not str((node.get("inputs") or {}).get("image") or (node.get("inputs") or {}).get("audio") or "").strip()
    }
    for nid in empty_loaders:
        workflow.pop(nid, None)
    if empty_loaders:
        for node in workflow.values():
            if isinstance(node, dict) and isinstance(node.get("inputs"), dict):
                for k, v in list(node["inputs"].items()):
                    if isinstance(v, list) and v and str(v[0]) in empty_loaders:
                        node["inputs"].pop(k, None)
    try:
        resp = await client.post(
            f"{base_url.rstrip('/')}/prompt",
            json={"prompt": workflow, "client_id": "jellyfish"},
            headers=headers,
        )
        resp.raise_for_status()
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"无法连接到 ComfyUI 服务器（{base_url.rstrip('/')}）：请确认 4090 实例已开机、ComfyUI 已启动且 SSH 隧道已连通"
        ) from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError(
            f"连接 ComfyUI 服务器超时（{base_url.rstrip('/')}）：服务器可能正在加载大模型或排队中，请稍后重试"
        ) from exc
    data = resp.json()
    prompt_id = data.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id.strip():
        raise ValueError(f"ComfyUI 提交未返回 prompt_id: {data}")
    return prompt_id.strip()


async def poll_comfyui_prompt(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str | None,
    prompt_id: str,
    *,
    expect_image: bool,
) -> PollObservation:
    """查询 ComfyUI /history/{prompt_id} 并提取图片或视频输出。"""
    headers = auth_headers(api_key)
    root = base_url.rstrip("/")
    resp = await client.get(f"{root}/history/{prompt_id}", headers=headers)
    resp.raise_for_status()
    data = resp.json()
    entry = data.get(prompt_id) if isinstance(data, dict) else None
    if not entry:
        return PollObservation("running")

    status_info = entry.get("status") or {}
    status_str = str(status_info.get("status_str") or "").lower()
    if status_str == "error":
        messages = status_info.get("messages") or []
        return PollObservation("failed", failure_message=str(messages)[:500] or "ComfyUI 执行失败")
    if status_info.get("completed") is False and status_str != "success":
        return PollObservation("running")

    outputs_map = entry.get("outputs") or {}
    results: list[MediaResult] = []
    target_keys = ("images",) if expect_image else ("gifs", "videos", "images")
    for node_out in outputs_map.values():
        if not isinstance(node_out, dict):
            continue
        for key in target_keys:
            items = node_out.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or not item.get("filename"):
                    continue
                fname = str(item["filename"])
                if not expect_image and key == "images" and not fname.lower().endswith((".mp4", ".webm", ".mov")):
                    continue
                query = urlencode({
                    "filename": fname,
                    "subfolder": item.get("subfolder") or "",
                    "type": item.get("type") or "output",
                })
                results.append(MediaResult(url=f"{root}/view?{query}", headers=headers or None))
    if not results:
        if status_info.get("completed") or status_str == "success":
            return PollObservation("failed", failure_message="ComfyUI 执行完成但未产生媒体输出")
        return PollObservation("running")
    return PollObservation("succeeded", tuple(results))
