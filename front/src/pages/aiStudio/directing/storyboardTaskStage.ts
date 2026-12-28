import { uiText } from '../../../uiText'

export function storyboardTaskStage(stage?: string) {
  if (!stage) return undefined
  if (stage.startsWith('writing_video_prompts:')) {
    const detail = stage.slice('writing_video_prompts:'.length)
    return `${uiText('正在编写视频与首帧提示词')}（第 ${detail} 镜）`
  }
  if (stage.startsWith('repairing_prompts:')) {
    const detail = stage.slice('repairing_prompts:'.length)
    return `${uiText('正在修正提示词冲突')}（第 ${detail} 镜）`
  }
  switch (stage) {
    case 'awaiting_storyboard_answer': return uiText('待你确认')
    case 'extracting_storyboard': return uiText('正在提取分镜草案与镜头拆分')
    case 'assembling_storyboard': return uiText('正在校验参考图并组装画布')
    case 'replanning_storyboard': return uiText('正在按确认结果重新规划分镜')
    case 'writing_video_prompts': return uiText('正在编写视频与首帧提示词')
    case 'reviewing_storyboard': return uiText('正在审查分镜连续性')
    case 'repairing_storyboard': return uiText('正在定向修正分镜冲突')
    case 'rechecking_storyboard': return uiText('正在复核分镜连续性')
    default: return undefined
  }
}
