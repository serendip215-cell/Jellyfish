import { useEffect, useRef, useState } from 'react'
import { Button, Dropdown, Space, Spin, message } from 'antd'
import { DownOutlined, DownloadOutlined, PlayCircleOutlined, StopOutlined } from '@ant-design/icons'
import { OpenAPI, StudioGenerationCanvasesService as Canvases, type CanvasDocument, type CanvasResolvedOutput } from '../../../services/generated'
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
  const [merging, setMerging] = useState(false)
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
  const readyVideoCount = allVideos.length - pendingVideos.length

  const mergeAndDownloadVideo = async () => {
    if (merging) return
    setMerging(true)
    const hide = message.loading(uiText('正在用 FFmpeg 合成整场视频，请稍候…'), 0)
    try {
      const base = (OpenAPI.BASE || '').replace(/\/$/, '')
      const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
      const resp = await fetch(`${base}/api/v1/studio/generation-canvases/${encodeURIComponent(canvasId)}/merge-video${qs}`, {
        method: 'POST',
        credentials: 'include',
      })
      if (!resp.ok) {
        let detail = uiText('视频合成失败')
        try {
          const err = await resp.json()
          if (err?.detail) detail = String(err.detail)
        } catch { /* ignore */ }
        message.error(detail)
        return
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const a = window.document.createElement('a')
      a.href = url
      a.download = `${(document.name || '整场成片').trim()}.mp4`
      window.document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 10000)
      message.success(uiText('整场视频合成完成，已开始下载！'))
    } catch (err) {
      message.error(err instanceof Error ? err.message : uiText('视频合成请求失败'))
    } finally {
      hide()
      if (mountedRef.current) setMerging(false)
    }
  }

  const runBatch = async (mode: BatchMode) => {
    if (progress) return
    stopRef.current = false
    const saved = await save()
    if (!saved) {
      message.warning(uiText('请先保存画布后再启动批量生成'))
      return
    }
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
      if (mode === 'all' && allVideos.length > 0) {
        void mergeAndDownloadVideo()
      }
    }
  }

  if (progress) {
    return (
      <Space size={8} style={{ padding: '4px 12px', borderRadius: 999, background: '#eff6ff', border: '1px solid #93c5fd' }}>
        <Spin size="small" />
        <span style={{ fontSize: 13, fontWeight: 500, color: '#1d4ed8', whiteSpace: 'nowrap' }}>
          {uiText('自动生成中')} ({progress.completed + 1}/{progress.total})：{progress.currentLabel}
        </span>
        <Button size="small" danger type="primary" icon={<StopOutlined />} onClick={() => { stopRef.current = true }}>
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
      label: `${uiText('一键全自动（首帧图 → 视频 → 自动合成下载）')}（${pendingImages.length + pendingVideos.length} ${uiText('项')}）`,
      disabled: !(pendingImages.length + pendingVideos.length),
      onClick: () => void runBatch('all'),
    }] : []),
  ]

  return (
    <Space size={10}>
      <Dropdown menu={{ items: menuItems }} trigger={['click']} disabled={!editable}>
        <button
          type="button"
          disabled={!editable}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 8,
            background: '#eff6ff',
            color: '#1d4ed8',
            border: '1.5px solid #2563eb',
            fontWeight: 700,
            fontSize: 15,
            height: 38,
            padding: '0 18px',
            borderRadius: 10,
            cursor: editable ? 'pointer' : 'not-allowed',
            opacity: editable ? 1 : 0.5,
            boxShadow: '0 2px 8px rgba(37, 99, 235, 0.14)',
            whiteSpace: 'nowrap',
          }}
        >
          <PlayCircleOutlined style={{ fontSize: 16 }} />
          <span>{uiText('一键批量生成')}</span>
          <DownOutlined style={{ fontSize: 12 }} />
        </button>
      </Dropdown>
      {allVideos.length > 0 && (
        <button
          type="button"
          disabled={readyVideoCount === 0 || merging}
          onClick={() => void mergeAndDownloadVideo()}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 8,
            background: readyVideoCount > 0 ? '#ecfdf5' : '#f8fafc',
            color: readyVideoCount > 0 ? '#047857' : '#64748b',
            border: readyVideoCount > 0 ? '1.5px solid #10b981' : '1.5px solid #cbd5e1',
            fontWeight: 700,
            fontSize: 15,
            height: 38,
            padding: '0 16px',
            borderRadius: 10,
            cursor: readyVideoCount > 0 && !merging ? 'pointer' : 'not-allowed',
            whiteSpace: 'nowrap',
          }}
        >
          {merging ? <Spin size="small" /> : <DownloadOutlined style={{ fontSize: 16 }} />}
          <span>{uiText('合成整场视频')} ({readyVideoCount}/{allVideos.length})</span>
        </button>
      )}
    </Space>
  )
}
