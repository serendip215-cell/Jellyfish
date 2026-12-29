# Jellyfish 项目长期备忘

## 待办
- **分镜画布创建中支持取消**：创建阶段卡片只显示「尚不可打开 / 正在提取分镜草案与镜头拆分」和「查看生成进度」，缺少取消入口。用户要求后续再改，先记录。相关文件：`front/src/pages/aiStudio/directing/WorkbenchCanvasCards.tsx`、`front/src/pages/aiStudio/directing/storyboardTaskStage.ts`；后端可复用 `POST /api/v1/film/tasks/{task_id}/cancel`。
- **场次切换栏放宽**：场次标签间距太紧、标题被省略号截断，需放宽间距/宽度让内容完整展示。相关文件：`front/src/pages/aiStudio/directing/WorkbenchManagementPage.tsx`（`.management-title-scenes`）、`front/src/pages/aiStudio/directing/workbench-management.css`（`gap: 4px`、按钮 `max-width: 160px` + ellipsis）。

## 本机环境要点
- ComfyUI 跑在远端 GPU 服务器（`cpod-1ze8lgaxgod5.podtcp.compshare.cn:26891` 的 `127.0.0.1:8188`），本地 Docker 的 `comfyui-4090` provider 指向 `http://host.docker.internal:8188`，靠本机 SSH 隧道打通。常驻服务配置：`~/Library/LaunchAgents/com.jellyfish.comfyui-tunnel.plist`，免密密钥 `~/.ssh/id_ed25519_comfy_tunnel`；**须用户在自己终端执行一次 `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jellyfish.comfyui-tunnel.plist` 才永久生效**，否则只能靠临时隧道。
- 角色声线自动化脚本在 `~/Documents/gitProject/drama-pipeline/`（详见其 README）。VoiceStudio 当前引擎 OmniVoice 仅支持标签式声线，无法表达古装稳重风格。

## 角色声音：当前状态与下一步
- 「我，最强毒士」6 个角色当前用的是 v2「稳重收敛」音色，已落库 Jellyfish；用户仍觉得不对味（不像古装真人）。
- 根因：OmniVoice 只有生理属性标签，且链路是「VoiceStudio 合成样本 → Jellyfish Qwen3-TTS 二次克隆」，把合成朗读腔克隆了两遍。
- 三个改进方向（待用户选）：
  1. **真人录 5~10 秒样本**直接上传 Jellyfish，绕开 VoiceStudio，质量上限最高（推荐）；
  2. **清空 `ref_text`** 触发 `x_vector_only`（见 `backend/app/core/integrations/comfyui/client.py:237`），只取音色不克隆合成腔调，改动最小，建议先拿高阳试听；
  3. 安装 VoiceStudio 的 **VoxCPM2**（`POST /models/install`，约 5GB，支持中文自由风格描述），但仍是二次克隆。
- 历史音色备份全在 `drama-pipeline/output/voices/backups/`（含用户最初手工上传的 6 条），可随时恢复。
