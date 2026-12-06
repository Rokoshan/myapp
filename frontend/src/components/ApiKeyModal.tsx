import { Input, Modal, Typography } from 'antd'
import { useState } from 'react'
import { setApiKey, useApiKey } from '../auth/apiKeyStore'

export function ApiKeyModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const current = useApiKey()
  const [value, setValue] = useState('')
  const required = !current

  const save = () => {
    if (!value.trim()) return
    setApiKey(value.trim())
    setValue('')
    onClose()
  }

  return (
    <Modal
      title="API Key"
      open={open || required}
      okText="บันทึก"
      cancelText="ยกเลิก"
      closable={!required}
      mask={{ closable: !required }}
      cancelButtonProps={{ style: required ? { display: 'none' } : undefined }}
      okButtonProps={{ disabled: !value.trim() }}
      onOk={save}
      onCancel={onClose}
    >
      <Typography.Paragraph type="secondary">
        ใส่ API Key สำหรับแก้ไขสูตร ระบบเก็บไว้เฉพาะแท็บนี้และจะลบเมื่อปิดแท็บ
      </Typography.Paragraph>
      <Input.Password autoFocus value={value} onChange={(e) => setValue(e.target.value)} onPressEnter={save} />
    </Modal>
  )
}
