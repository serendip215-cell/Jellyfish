# ComfyUI 工作流目录说明

将你在 ComfyUI 网页端调好并导出的 **API 格式工作流 JSON**（ComfyUI 右上角「设置 → 启用 Dev Mode → Save (API Format)」）放到此目录，并在 `registry.json` 里登记，即可在 Jellyfish 网页中直接作为模型调用。

## 支持的自动替换占位符

Jellyfish 提交任务给 ComfyUI 服务器前，会自动把对应字段注入工作流 JSON：

| 占位符 | 含义 | 适用节点示例 |
| :--- | :--- | :--- |
| `{{PROMPT}}` | 当前镜头提示词 | `CLIPTextEncode.inputs.text` |
| `{{WIDTH}}` / `{{HEIGHT}}` | 自动按 `9:16` / `16:9` 换算的宽高（整数） | `EmptyLatentImage` / `WanImageToVideo` |
| `{{FRAMES}}` | 自动按音频时长或视频秒数换算的 `4n+1` 帧数（整数） | `WanImageToVideo.inputs.length` |
| `{{SEED}}` | 随机种子（整数） | `KSampler.inputs.seed` |
| `{{REF_IMAGE_1}}` ~ `{{REF_IMAGE_4}}` | 自动上传到 ComfyUI 的多张角色/场景参考图文件名 | `LoadImage.inputs.image` |
| `{{FIRST_FRAME}}` / `{{LAST_FRAME}}` | 自动上传的首帧 / 尾帧文件名 | `LoadImage.inputs.image` |
| `{{AUDIO_FILE}}` | 自动上传的 VoiceStudio 音频文件名 | `LoadAudio.inputs.audio` |

## 如何使用
1. 在优云智算打开 4090 ComfyUI，验证单张工作流可正常出图/出片；
2. 导出 API JSON，把里面写死的提示词、图片文件名、音频文件名、宽高和帧数改成上面的 `{{...}}` 占位符；
3. 覆盖本目录下的 `qwen_edit.json` / `wan22_i2v.json` / `wan22_talk.json`（或在 `registry.json` 里新增自定义模型名）。
