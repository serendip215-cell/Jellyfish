import { useUiText } from '../../../uiText'
import type { ReactNode } from 'react'
import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Modal, Spin } from 'antd'
import { ApiError, StudioGenerationCanvasesService as Canvases, type CanvasRead } from '../../../services/generated'
import { apiErrorMessage } from '../../../services/apiErrorMessage'
import { WorkbenchModal } from '../../../components/workbench/WorkbenchModal'

const stopBusyCodes = new Set(['RUN_SCOPE_BUSY', 'CANVAS_TASK_BUSY', 'STORYBOARD_BUSY'])
const errorCode = (reason: unknown) => reason instanceof ApiError ? String(reason.body?.data?.code || '') : ''
const wait = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds))

/** 两个入口共同核对保存修订，提交未知时只核实原画布。 */
export function CanvasDeletionDialog({ projectId, canvasId, workbench, checking, blockedReason, errorAction, canDelete, onClose, onDeleted, onFailure }: {
  projectId: string; canvasId: string; workbench?: boolean; checking?: boolean; blockedReason?: string
  errorAction?: ReactNode; canDelete: () => boolean | Promise<boolean>; onClose: () => void; onDeleted: () => void; onFailure: (reason: string) => void
}) {
  const uiText = useUiText()
  const [basis, setBasis] = useState<CanvasRead>()
  const [busy, setBusy] = useState(false)
  const [unknown, setUnknown] = useState(false)
  const [error, setError] = useState('')
  const [stoppable, setStoppable] = useState(false)
  const [stopping, setStopping] = useState(false)
  const live = useRef(false)
  const callbacks = useRef({ onClose, onDeleted, onFailure })
  callbacks.current = { onClose, onDeleted, onFailure }
  const available = !checking && !blockedReason

  useEffect(() => {
    live.current = true
    return () => { live.current = false }
  }, [])

  useEffect(() => {
    if (!available || basis) return
    let active = true
    void Canvases.canvasGet({ projectId, canvasId }).then(response => {
      if (!active) return
      if (!response.data) throw new Error(uiText("无法核对画布当前保存修订"))
      setBasis(response.data)
    }).catch(reason => {
      if (!active) return
      if (reason instanceof ApiError && reason.status === 404) callbacks.current.onDeleted()
      else callbacks.current.onFailure(apiErrorMessage(reason))
      callbacks.current.onClose()
    })
    return () => { active = false }
  }, [uiText, available, basis, projectId, canvasId])

  const confirm = async () => {
    if (!basis || busy || !available || unknown) return
    setBusy(true); setError('')
    let submitted = false
    try {
      if (!await canDelete()) {
        setError(uiText("当前无法删除，请核对编辑权、保存状态或活动任务后重试。"))
        return
      }
      if (!live.current) return
      submitted = true
      await Canvases.canvasDelete({ projectId, canvasId, expectedRevision: basis.revision })
      if (!live.current) return
      callbacks.current.onDeleted()
      callbacks.current.onClose()
    } catch (reason) {
      if (!live.current) return
      if (!submitted) setError(apiErrorMessage(reason))
      else if (reason instanceof ApiError && reason.status === 409 && stopBusyCodes.has(errorCode(reason))) {
        setStoppable(true)
        setError(apiErrorMessage(reason))
      } else if (reason instanceof ApiError && reason.status < 500) {
        if (reason.status === 404) callbacks.current.onDeleted()
        else callbacks.current.onFailure(apiErrorMessage(reason))
        callbacks.current.onClose()
      } else {
        setUnknown(true)
        setError(uiText("删除结果未确认，请核实画布状态后重试"))
      }
    } finally { if (live.current) setBusy(false) }
  }

  const stopAndDelete = async () => {
    if (!basis || busy || !available || unknown) return
    const revision = basis.revision
    setBusy(true); setStopping(true); setError('')
    try {
      await Canvases.canvasStop({ projectId, canvasId })
      if (!live.current) return
      const deadline = Date.now() + 30000
      while (Date.now() < deadline) {
        if (!live.current) return
        try {
          await Canvases.canvasDelete({ projectId, canvasId, expectedRevision: revision })
          if (!live.current) return
          callbacks.current.onDeleted()
          callbacks.current.onClose()
          return
        } catch (reason) {
          if (!live.current) return
          if (reason instanceof ApiError && reason.status === 409 && stopBusyCodes.has(errorCode(reason))) {
            await wait(1000)
            continue
          }
          if (reason instanceof ApiError && reason.status === 404) {
            callbacks.current.onDeleted()
            callbacks.current.onClose()
            return
          }
          if (reason instanceof ApiError && reason.status < 500) {
            if (stopBusyCodes.has(errorCode(reason))) {
              setStoppable(true)
              setError(apiErrorMessage(reason))
            } else {
              callbacks.current.onFailure(apiErrorMessage(reason))
              callbacks.current.onClose()
            }
            return
          }
          setUnknown(true)
          setError(uiText("删除结果未确认，请核实画布状态后重试"))
          return
        }
      }
      setStoppable(true)
      setError(uiText("已请求停止生成，但任务尚未结束；请稍候重试删除"))
    } catch (reason) {
      if (live.current) setError(apiErrorMessage(reason))
    } finally {
      if (live.current) { setBusy(false); setStopping(false) }
    }
  }

  const verify = async () => {
    if (busy || !unknown) return
    setBusy(true)
    try {
      await Canvases.canvasGet({ projectId, canvasId })
      if (!live.current) return
      callbacks.current.onFailure('画布仍存在；删除尚未完成，可重试')
      callbacks.current.onClose()
    } catch (reason) {
      if (!live.current) return
      if (reason instanceof ApiError && reason.status === 404) {
        callbacks.current.onDeleted()
        callbacks.current.onClose()
      } else setError(uiText("画布状态核实失败，删除结果仍未确认，请重试核实"))
    } finally { if (live.current) setBusy(false) }
  }

  const Dialog = workbench ? WorkbenchModal : Modal
  return <Dialog open width={480} title={uiText("删除画布")} onCancel={onClose}
    closable={!busy && !unknown} keyboard={!busy && !unknown} maskClosable={false}
    footer={unknown
      ? <Button type="primary" loading={busy} onClick={() => void verify()}>{uiText("核实画布状态")}</Button>
      : <>
        <Button onClick={onClose} disabled={busy}>{uiText("取消")}</Button>
        {stoppable
          ? <Button danger type="primary" loading={busy} disabled={!basis || !available}
              onClick={() => void stopAndDelete()}>{stopping ? uiText("正在停止并删除") : uiText("停止并删除")}</Button>
          : <Button danger type="primary" loading={busy} disabled={!basis || !available}
              onClick={() => void confirm()}>{uiText("确认删除")}</Button>}
      </>}>
    {checking || (available && !basis) ? <Spin aria-label={uiText("正在核对画布状态")} /> : null}
    {blockedReason && <Alert type="warning" showIcon message={blockedReason} />}
    {basis && <p>{uiText("将删除「")}{basis.document.name}{uiText("」整张画布及其运行历史。删除后无法恢复，文件及其他使用关系会保留。")}</p>}
    {stoppable && <p>{uiText("可先停止当前生成，再删除画布。")}</p>}
    {error && <Alert type="error" showIcon message={error} action={errorAction} />}
  </Dialog>
}
