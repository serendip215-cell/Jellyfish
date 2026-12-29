"""ComfyUI 客户端提交参数与音频适配单测。"""

from __future__ import annotations

import base64
import io
import json
import wave

import pytest

from app.core.contracts.provider_media import ProviderVideoFrames, ProviderVideoInput
from app.core.integrations.comfyui import client as comfyui_client
from app.core.integrations.comfyui.client import (
    _resolve_dimensions,
    frames_covering_seconds,
    pad_wav_with_silence,
    submit_comfyui_prompt,
)

PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(b"fake-png").decode("ascii")


def make_wav(seconds: float, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x01\x00" * int(seconds * rate))
    return buffer.getvalue()


def wav_duration(raw: bytes) -> float:
    with wave.open(io.BytesIO(raw), "rb") as reader:
        return reader.getnframes() / reader.getframerate()


class FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: dict):
        self._payload = payload
        self.content = b""

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class FakeComfyClient:
    def __init__(self):
        self.prompts: list[dict] = []
        self.uploads: list[tuple[str, bytes]] = []

    async def post(self, url: str, **kwargs):
        if url.endswith("/upload/image"):
            filename, raw, _mime = kwargs["files"]["image"]
            self.uploads.append((filename, raw))
            return FakeResponse({"name": filename, "subfolder": ""})
        if url.endswith("/prompt"):
            self.prompts.append(kwargs["json"]["prompt"])
            return FakeResponse({"prompt_id": "prompt-1"})
        raise AssertionError(f"unexpected POST {url}")


def video_input(**overrides) -> ProviderVideoInput:
    data = {
        "prompt": "镜头描述",
        "model": "comfyui/wan22-i2v",
        "ratio": "9:16",
        "seconds": 6,
        "frame_references": ProviderVideoFrames(first_frame=PNG_DATA_URL),
    }
    data.update(overrides)
    return ProviderVideoInput(**data)


def find_node(workflow: dict, class_type: str) -> dict:
    matches = [node for node in workflow.values() if node.get("class_type") == class_type]
    assert len(matches) == 1, f"expected one {class_type}, got {len(matches)}"
    return matches[0]


@pytest.mark.asyncio
async def test_i2v_keeps_model_and_honors_requested_seconds_despite_voice_clone(monkeypatch) -> None:
    async def fail_tts(*args, **kwargs):
        raise AssertionError("i2v 不应调用 TTS 或切到对口型工作流")

    monkeypatch.setattr(comfyui_client, "synthesize_qwen3_tts", fail_tts)
    fake = FakeComfyClient()
    await submit_comfyui_prompt(
        fake, "http://comfy", None,
        video_input(seconds=15, voice_clone={"ref_audio_data_url": "data:audio/wav;base64,AA==", "dialogue_text": "你好"}),
    )
    workflow = fake.prompts[0]
    node = find_node(workflow, "WanImageToVideo")
    assert node["inputs"]["width"] == 720
    assert node["inputs"]["height"] == 1280
    assert node["inputs"]["length"] == comfyui_client.seconds_to_wan_frames(15, fps=16)
    assert not any(n.get("class_type") == "MultiTalkWav2VecEmbeds" for n in workflow.values())


@pytest.mark.asyncio
async def test_talk_uses_requested_duration_and_pads_short_audio(monkeypatch) -> None:
    async def short_tts(*args, **kwargs):
        return "tts.wav", make_wav(1.0)

    monkeypatch.setattr(comfyui_client, "synthesize_qwen3_tts", short_tts)
    fake = FakeComfyClient()
    await submit_comfyui_prompt(
        fake, "http://comfy", None,
        video_input(
            model="comfyui/wan22-talk",
            seconds=6,
            voice_clone={"ref_audio_data_url": "data:audio/wav;base64,AA==", "dialogue_text": "你好"},
        ),
    )
    workflow = fake.prompts[0]
    frames = frames_covering_seconds(1.5, fps=25)
    assert frames == 41
    assert find_node(workflow, "MultiTalkWav2VecEmbeds")["inputs"]["num_frames"] == frames
    assert find_node(workflow, "ImageResizeKJv2")["inputs"]["width"] == 720
    assert find_node(workflow, "ImageResizeKJv2")["inputs"]["height"] == 1280
    assert find_node(workflow, "WanVideoImageToVideoMultiTalk")["inputs"]["width"] == 720
    assert find_node(workflow, "VHS_VideoCombine")["inputs"]["trim_to_audio"] is False
    padded_uploads = [raw for name, raw in fake.uploads if name.endswith(".wav")]
    assert padded_uploads
    assert abs(wav_duration(padded_uploads[-1]) - frames / 25) < 0.02


@pytest.mark.asyncio
async def test_talk_rejects_dialogue_longer_than_shot(monkeypatch) -> None:
    async def long_tts(*args, **kwargs):
        return "tts.wav", make_wav(8.0)

    monkeypatch.setattr(comfyui_client, "synthesize_qwen3_tts", long_tts)
    fake = FakeComfyClient()
    with pytest.raises(ValueError, match="超过镜头时长"):
        await submit_comfyui_prompt(
            fake, "http://comfy", None,
            video_input(
                model="comfyui/wan22-talk",
                seconds=6,
                voice_clone={"ref_audio_data_url": "data:audio/wav;base64,AA==", "dialogue_text": "很长的一段台词"},
            ),
        )
    assert fake.prompts == []


@pytest.mark.asyncio
async def test_talk_requires_audio_source() -> None:
    fake = FakeComfyClient()
    with pytest.raises(ValueError, match="对口型工作流需要台词配音"):
        await submit_comfyui_prompt(fake, "http://comfy", None, video_input(model="comfyui/wan22-talk", seconds=6))
    assert fake.prompts == []


def test_frames_covering_seconds_rounds_up_to_4n_plus_1() -> None:
    assert frames_covering_seconds(5, fps=25) == 125
    assert frames_covering_seconds(6, fps=25) == 153
    assert frames_covering_seconds(6, fps=16) == 97
    for seconds in (1, 3, 5, 6):
        assert frames_covering_seconds(seconds, fps=25) >= seconds * 25
        assert frames_covering_seconds(seconds, fps=25) % 4 == 1


def test_pad_wav_with_silence_and_non_wav() -> None:
    padded = pad_wav_with_silence(make_wav(1.0), 2.12)
    assert padded is not None
    assert abs(wav_duration(padded) - 2.12) < 0.02
    assert pad_wav_with_silence(b"not-a-wav", 2.0) is None
    longer = make_wav(3.0)
    assert pad_wav_with_silence(longer, 2.0) == longer


def test_resolve_dimensions_supports_ratio_and_resolution() -> None:
    assert _resolve_dimensions("9:16", None) == (720, 1280)
    assert _resolve_dimensions("9:16", "480p") == (480, 832)
    assert _resolve_dimensions("9:16", "720p") == (720, 1280)
    assert _resolve_dimensions("16:9", "720p") == (1280, 720)
    assert _resolve_dimensions("9:16", "768x1024") == (768, 1024)
