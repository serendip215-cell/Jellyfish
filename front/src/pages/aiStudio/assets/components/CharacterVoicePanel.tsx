import { useEffect, useRef, useState } from 'react'
import { Button, Input, Popconfirm, Space, Tag, message } from 'antd'
import { AudioOutlined, DeleteOutlined, UploadOutlined } from '@ant-design/icons'
import { OpenAPI } from '../../../../services/generated'
import { useUiText } from '../../../../uiText'

type CharacterVoiceInfo = {
  character_id: string
  filename: string
  content_type: string
  ref_text: string
  updated_at?: string | null
}

export function CharacterVoicePanel({ characterId }: { characterId?: string }) {
  const uiText = useUiText()
  const [voice, setVoice] = useState<CharacterVoiceInfo | null>(null)
  const [refText, setRefText] = useState('')
  const [loading, setLoading] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [version, setVersion] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const base = (OpenAPI.BASE || '').replace(/\/$/, '')

  useEffect(() => {
    if (!characterId) return
    let active = true
    setLoading(true)
    fetch(`${base}/api/v1/studio/characters/${encodeURIComponent(characterId)}/voice`, { credentials: 'include' })
      .then(r => r.json())
      .then(body => {
        if (!active) return
        const data = body?.data ?? null
        setVoice(data)
        setRefText(data?.ref_text || '')
      })
      .catch(() => {})
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [base, characterId])

  if (!characterId) return null

  const uploadFile = async (file: File) => {
    setUploading(true)
    try {
      const form = new FormData()
      form.append('file', file)
      form.append('ref_text', refText)
      const resp = await fetch(`${base}/api/v1/studio/characters/${encodeURIComponent(characterId)}/voice`, {
        method: 'POST',
        body: form,
        credentials: 'include',
      })
      const body = await resp.json()
      if (!resp.ok) {
        message.error(body?.detail || uiText('上传音色失败'))
        return
      }
      setVoice(body?.data ?? null)
      setVersion(v => v + 1)
      message.success(uiText('角色参考音色已保存，后续台词镜头将自动克隆该音色！'))
    } finally {
      setUploading(false)
    }
  }

  const saveRefTextOnly = async () => {
    if (!voice) return
    setUploading(true)
    try {
      const form = new FormData()
      form.append('ref_text', refText)
      const resp = await fetch(`${base}/api/v1/studio/characters/${encodeURIComponent(characterId)}/voice`, {
        method: 'POST',
        body: form,
        credentials: 'include',
      })
      const body = await resp.json()
      if (resp.ok) {
        setVoice(body?.data ?? voice)
        message.success(uiText('参考文本已保存'))
      }
    } finally {
      setUploading(false)
    }
  }

  const removeVoice = async () => {
    setUploading(true)
    try {
      const resp = await fetch(`${base}/api/v1/studio/characters/${encodeURIComponent(characterId)}/voice`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (resp.ok) {
        setVoice(null)
        setRefText('')
        message.success(uiText('已删除角色音色样本'))
      }
    } finally {
      setUploading(false)
    }
  }

  const audioUrl = `${base}/api/v1/studio/characters/${encodeURIComponent(characterId)}/voice/audio?v=${version}`

  return (
    <div style={{
      marginTop: 12,
      padding: 12,
      borderRadius: 10,
      border: '1px solid #d9e2ec',
      background: '#f8fafc',
      display: 'flex',
      flexDirection: 'column',
      gap: 8,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <Space size={6}>
          <AudioOutlined style={{ color: '#2563eb' }} />
          <strong style={{ fontSize: 13 }}>{uiText('角色参考音色（Qwen3-TTS 克隆配音）')}</strong>
          {voice ? <Tag color="blue">{voice.filename}</Tag> : <Tag>{uiText('未配置')}</Tag>}
        </Space>
        <Space size={6}>
          <input
            ref={inputRef}
            type="file"
            accept="audio/*,.wav,.mp3,.m4a,.flac,.ogg"
            style={{ display: 'none' }}
            onChange={e => {
              const f = e.target.files?.[0]
              e.target.value = ''
              if (f) void uploadFile(f)
            }}
          />
          <Button size="small" type="primary" icon={<UploadOutlined />} loading={uploading} disabled={loading}
            onClick={() => inputRef.current?.click()}>
            {voice ? uiText('替换音频') : uiText('上传 5~10 秒音频')}
          </Button>
          {voice && (
            <Popconfirm title={uiText('确认删除该角色的参考音色？')} okText={uiText('删除')} cancelText={uiText('取消')} onConfirm={() => void removeVoice()}>
              <Button size="small" danger icon={<DeleteOutlined />} loading={uploading} />
            </Popconfirm>
          )}
        </Space>
      </div>
      <small style={{ color: '#64748b' }}>
        {uiText('上传一段 5~10 秒清晰人声（WAV/MP3），画布中有该角色台词的镜头将自动克隆音色并驱动 InfiniteTalk 对口型。')}
      </small>
      {voice && (
        <>
          <audio key={version} controls src={audioUrl} style={{ width: '100%', height: 36 }} />
          <Space.Compact style={{ width: '100%' }}>
            <Input
              size="small"
              value={refText}
              onChange={e => setRefText(e.target.value)}
              placeholder={uiText('可选：填写这段参考音频里说的话（填了音色还原度更高）')}
            />
            <Button size="small" loading={uploading} onClick={() => void saveRefTextOnly()}>{uiText('保存文本')}</Button>
          </Space.Compact>
        </>
      )}
    </div>
  )
}
