"""ComfyUI 图像与视频能力声明。"""

from __future__ import annotations

from app.core.contracts.video_generation import AudioCapability
from app.core.integrations.image_capabilities import ImageModelCapability
from app.core.integrations.video_capabilities import ALLOWED_RATIOS, VideoModelCapability

_COMFYUI_IMAGE_DEFAULT = ImageModelCapability(
    supports_seed=True,
    supports_watermark=False,
    max_reference_images=4,
    min_n=1,
    max_n=4,
)

_COMFYUI_AUDIO_SUPPORTED = AudioCapability(declaration="supported", connected=True)

_COMFYUI_VIDEO_DEFAULT = VideoModelCapability(
    supports_seed=True,
    supports_watermark=False,
    allowed_ratios=set(ALLOWED_RATIOS),
    default_ratio="9:16",
    min_seconds=1,
    max_seconds=30,
    native_audio_output=_COMFYUI_AUDIO_SUPPORTED,
    audio_reference_input=_COMFYUI_AUDIO_SUPPORTED,
    default_audio=True,
    seconds_by_resolution={
        "720p": tuple(range(1, 31)),
        "480p": tuple(range(1, 31)),
    },
)


def resolve_comfyui_image_capability(model: str | None) -> ImageModelCapability:
    return _COMFYUI_IMAGE_DEFAULT


def resolve_comfyui_video_capability(model: str | None) -> VideoModelCapability:
    return _COMFYUI_VIDEO_DEFAULT
