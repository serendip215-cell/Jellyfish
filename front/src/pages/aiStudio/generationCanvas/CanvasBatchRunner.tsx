import { useEffect, useRef, useState } from 'react'
import { Button, Dropdown, Space, Spin, message } from 'antd'
import { DownOutlined, PlayCircleOutlined, StopOutlined } from '@ant-design/icons'
import { StudioGenerationCanvasesService as Canvases, type CanvasDocument, type CanvasResolvedOutput } from '../../../services/generated'
import { useUiText } from '../../../uiText'
import { activeNode } from './useGenerationCanvasRuntime'

type BatchMode = 'images' | 'videos' | 'all'

type BatchProgress = {
  mode: BatchMode
  completed: number
  total: number
  currentLabel: string
}

function orderedModelCards(document: CanvasDocument, types: Array<'model.image' | 'model.video'>) {
  const byId = new Map((document.cards || []).map(card => [card.id, card]))
  const ordered: Array<{ id: string; type: 'model.image' | 'model.video'; label: string }> = []
  const seen = new Set<string>()
  const shots = document.storyboard?.shots || []
  shots.forEach((shot, idx) => {
    const shotTitle = `镜头 ${String(idx + 1).padStart(2, '0')}`
    for (const cardId of shot.model_card_ids || []) {
      const card = byId.get(cardId)
      if (!card || seen.has(card.id) || !types.includes(card.type as 'model.image' | 'model.video')) continue
      seen.add(card.id)
      const kind = card.type === 'model.image' ? '首帧图' : '视频'
      ordered.push({ id: card.id, type: card.type as 'model.image' | 'model.video', label: `${shotTitle} ${kind}` })
    }
  })
  for (const card of document.cards || []) {
    if (seen.has(card.id) || !types.includes(card.type as 'model.image' | 'model.video')) continue
    seen.add(card.id)
    const kind = card.type === 'model.image' ? '图片' : '视频'
    ordered.push({ id: card.id, type: card.type as 'model.image' | 'model.video', label: `${kind} ${ordered.length + 1}` })
  }
  return ordered
}

const sleep = (ms: number) => new Promise(resolve => window.setTimeout(resolve, ms))

export function CanvasBatchRunner({
  projectId,
  canvasId,
  document,
  currentOutputs,
  editable,
  save,
}: {
  projectId: string
  canvasId?: string | null
  document?: CanvasDocument
  currentOutputs: Record<string, CanvasResolvedOutput[]>
  editable: boolean
  save: () => Promise<boolean>
}) {
  const uiText = useUiText()
  const [progress, setProgress] = useState<BatchProgress>()
  const stopRef = useRef(false)
  const mountedRef = useRef(true)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      stopRef.current = true
    }
  }, [])

  if (!canvasId || !document) return null

  const allImages = orderedModelCards(document, ['model.image'])
  const allVideos = orderedModelCards(document, ['model.video'])
  if (!allImages.length && !allVideos.length) return null

  const pendingImages = allImages.filter(item => !(currentOutputs[item.id]?.length))
  const pendingVideos = allVideos.filter(item => !(currentOutputs[item.id]?.length))

  const runBatch = async (mode: BatchMode) => {
    if (progress) return
    stopRef.current = false
    const saved = await save()
    if (!saved) {
      message.warning(uiText('请先保存画布后再启动批量生成'))
      return
    }
    // In 'all' mode, run each shot's pending image first, then all pending videos (or pair-by-pair: image -> video).
    const queue = mode === 'images'
      ? pendingImages
      : mode === 'videos'
        ? pendingVideos
        : orderedModelCards(document, ['model.image', 'model.video']).filter(item => !(currentOutputs[item.id]?.length))

    if (!queue.length) {
      message.info(uiText('当前没有需要生成的空白卡片'))
      return
    }

    let succeeded = 0
    let skipped = 0
    let failed = 0
    let lastError = ''

    for (let i = 0; i < queue.length; i++) {
      if (stopRef.current || !mountedRef.current) break
      const item = queue[i]
      setProgress({ mode, completed: i, total: queue.length, currentLabel: item.label })

      try {
        const pre = await Canvases.canvasPrecheck({
          projectId,
          canvasId,
          requestBody: { card_id: item.id, kind: 'single' },
        })
        const preview = pre.data
        if (!preview?.can_run || !preview.preview_token) {
          skipped += 1
          continue
        }
        const submitResp = await Canvases.canvasRunSubmit({
          projectId,
          canvasId,
          requestBody: { request_id: crypto.randomUUID(), preview_token: preview.preview_token },
        })
        const runId = submitResp.data?.run_id
        if (!runId) {
          failed += 1
          continue
        }

        // Wait serially until this single GPU job finishes before submitting the next one.
        while (!stopRef.current && mountedRef.current) {
          await sleep(3000)
          if (stopRef.current || !mountedRef.current) break
          const rt = await Canvases.canvasRuntime({ projectId, canvasId })
          const runs = rt.data?.runs || []
          const targetRun = runs.find(r => r.id === runId)
          const node = targetRun?.nodes?.find(n => n.card_id === item.id)
          if (!node) continue
          if (activeNode(node)) continue
          if (node.status === 'succeeded') {
            succeeded += 1
          } else {
            failed += 1
            lastError = node.error_message || uiText('生成失败')
          }
          break
        }
        // Stop immediately on connection/server-down error instead of failing the rest of the queue.
        if (lastError && (lastError.includes('无法连接') || lastError.includes('ConnectError') || lastError.includes('502'))) {
          break
        }
      } catch (err) {
        failed += 1
        lastError = err instanceof Error ? err.message : uiText('提交失败')
        break
      }
    }

    if (!mountedRef.current) return
    setProgress(undefined)
    if (stopRef.current) {
      message.info(uiText('已停止批量生成：已完成 {{succeeded}} 项', { succeeded }))
    } else if (failed > 0) {
      message.error(uiText('批量生成中止：成功 {{succeeded}}，失败 {{failed}}（{{error}}）', {
        succeeded, failed, error: lastError,
      }))
    } else if (skipped > 0) {
      message.warning(uiText('批量生成完成：成功 {{succeeded}} 项，跳过 {{skipped}} 项（请先生成对应首帧图）', {
        succeeded, skipped,
      }))
    } else {
      message.success(uiText('批量生成全部完成：共成功 {{succeeded}} 项！', { succeeded }))
    }
  }

  if (progress) {
    return (
      <Space size={8} style={{ padding: '2px 10px', borderRadius: 999, background: 'var(--wb-inset, #f5f5f7)' }}>
        <Spin size="small" />
        <span style={{ fontSize: 12, whiteSpace: 'nowrap' }}>
          {uiText('自动生成中')} ({progress.completed + 1}/{progress.total})：{progress.currentLabel}
        </span>
        <Button size="small" danger icon={<StopOutlined />} onClick={() => { stopRef.current = true }}>
          {uiText('停止')}
        </Button>
      </Space>
    )
  }

  const menuItems = [
    ...(allImages.length ? [{
      key: 'images',
      label: `${uiText('一键生成全部首帧图')}（${pendingImages.length}/${allImages.length} ${uiText('待生成')}）`,
      disabled: !pendingImages.length,
      onClick: () => void runBatch('images'),
    }] : []),
    ...(allVideos.length ? [{
      key: 'videos',
      label: `${uiText('一键生成全部视频')}（${pendingVideos.length}/${allVideos.length} ${uiText('待生成')}）`,
      disabled: !pendingVideos.length,
      onClick: () => void runBatch('videos'),
    }] : []),
    ...(allImages.length && allVideos.length ? [{
      key: 'all',
      label: `${uiText('一键全自动（首帧图 → 视频连跑）')}（${pendingImages.length + pendingVideos.length} ${uiText('项')}）`,
      disabled: !(pendingImages.length + pendingVideos.length),
      onClick: () => void runBatch('all'),
    }] : []),
  ]

  return (
    <Dropdown menu={{ items: menuItems }} trigger={['click']} disabled={!editable}>
      <Button type="primary" size="small" icon={<PlayCircleOutlined />} disabled={!editable}>
        {uiText('一键批量生成')} <DownOutlined />
      </Button>
    </Dropdown>
  )
}
