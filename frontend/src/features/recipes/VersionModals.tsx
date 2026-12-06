import { App, DatePicker, Form, Input, Modal, Typography } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import type { RecipeVersionSummary } from '../../api/types'
import { errorMessage } from '../../lib/errors'
import { useDiscardVersion, usePublishVersion } from './api'

interface Props {
  version: RecipeVersionSummary | null
  onClose: () => void
  onDone?: () => void
}

export function PublishModal({ version, onClose, onDone }: Props) {
  const { message } = App.useApp()
  const publish = usePublishVersion()
  const [form] = Form.useForm<{ effective_from: Dayjs }>()

  const submit = async () => {
    if (!version) return
    const { effective_from } = await form.validateFields()
    try {
      await publish.mutateAsync({
        versionId: version.id,
        effective_from: effective_from.format('YYYY-MM-DD'),
        lock_version: version.lock_version,
      })
      message.success(`Publish V${version.version_no} แล้ว`)
      onClose()
      onDone?.()
    } catch (error) {
      message.error(errorMessage(error))
    }
  }

  return (
    <Modal
      title={version ? `Publish V${version.version_no}` : 'Publish'}
      open={!!version}
      okText="Publish"
      cancelText="ยกเลิก"
      confirmLoading={publish.isPending}
      destroyOnHidden
      onOk={submit}
      onCancel={onClose}
    >
      <Typography.Paragraph type="secondary">
        หลัง Publish จะแก้ไขสูตรเวอร์ชันนี้ไม่ได้ หากต้องเปลี่ยนให้คัดลอกเป็นเวอร์ชันใหม่
      </Typography.Paragraph>
      <Form form={form} layout="vertical" preserve={false} initialValues={{ effective_from: dayjs().add(1, 'day') }}>
        <Form.Item name="effective_from" label="มีผลตั้งแต่วันที่" rules={[{ required: true, message: 'เลือกวันที่' }]}>
          <DatePicker format="DD/MM/YYYY" style={{ width: '100%' }} />
        </Form.Item>
      </Form>
    </Modal>
  )
}

export function DiscardModal({ version, onClose, onDone }: Props) {
  const { message } = App.useApp()
  const discard = useDiscardVersion()
  const [form] = Form.useForm<{ reason: string }>()

  const submit = async () => {
    if (!version) return
    const { reason } = await form.validateFields()
    try {
      await discard.mutateAsync({ versionId: version.id, reason: reason.trim(), lock_version: version.lock_version })
      message.success(`ยกเลิก V${version.version_no} แล้ว`)
      onClose()
      onDone?.()
    } catch (error) {
      message.error(errorMessage(error))
    }
  }

  return (
    <Modal
      title={version ? `ยกเลิก V${version.version_no}` : 'ยกเลิก'}
      open={!!version}
      okText="ยืนยันยกเลิก"
      okButtonProps={{ danger: true }}
      cancelText="ปิด"
      confirmLoading={discard.isPending}
      destroyOnHidden
      onOk={submit}
      onCancel={onClose}
    >
      <Form form={form} layout="vertical" preserve={false}>
        <Form.Item
          name="reason"
          label="เหตุผล"
          rules={[{ required: true, whitespace: true, message: 'กรุณาระบุเหตุผล' }, { max: 1000 }]}
        >
          <Input.TextArea rows={3} />
        </Form.Item>
      </Form>
    </Modal>
  )
}
