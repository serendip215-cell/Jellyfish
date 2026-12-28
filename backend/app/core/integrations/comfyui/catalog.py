"""ComfyUI 本地工作流目录注册。"""

from __future__ import annotations

import json
from pathlib import Path

from app.core.contracts.model_catalog import ProviderModelCandidate
from app.models.llm import ModelCategoryKey

WORKFLOWS_DIR = Path(__file__).resolve().parents[4] / "workflows"


def load_workflow_registry() -> list[dict]:
    registry_path = WORKFLOWS_DIR / "registry.json"
    if not registry_path.exists():
        return []
    try:
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        return data.get("models", []) if isinstance(data, dict) else []
    except Exception:
        return []


def build_comfyui_catalog() -> tuple[ProviderModelCandidate, ...]:
    entries: list[ProviderModelCandidate] = []
    for item in load_workflow_registry():
        name = str(item.get("name") or "").strip()
        category = str(item.get("category") or "").strip()
        if not name or category not in {"image", "video"}:
            continue
        entries.append(
            ProviderModelCandidate(
                name=name,
                category=ModelCategoryKey(category),
                description=str(item.get("description") or ""),
            )
        )
    if entries:
        return tuple(entries)
    return (
        ProviderModelCandidate(name="comfyui/qwen-edit", category=ModelCategoryKey.image, description="ComfyUI 多参考图锁脸生图 (Qwen-Image-Edit)"),
        ProviderModelCandidate(name="comfyui/wan22-i2v", category=ModelCategoryKey.video, description="ComfyUI 纯动作图生视频 (Wan 2.2 I2V)"),
        ProviderModelCandidate(name="comfyui/wan22-talk", category=ModelCategoryKey.video, description="ComfyUI 音频驱动对口型视频 (Wan 2.2 + InfiniteTalk)"),
    )


COMFYUI_MODELS: tuple[ProviderModelCandidate, ...] = build_comfyui_catalog()
