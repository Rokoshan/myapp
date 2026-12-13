import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Form, Input, Modal, Popconfirm, Space, Table } from 'antd'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDateTime } from '../../lib/format'

interface ExclusionValues {
  product_code: string
  product_name?: string | null
  note?: string | null
}
interface Exclusion extends ExclusionValues {
  updated_by: string | null
  updated_at: string
}
type Action = { type: 'save'; values: ExclusionValues } | { type: 'restore'; code: string }

export function ExclusionsModal({ initialValues, canEdit, onClose }: {
  initialValues: Partial<ExclusionValues>; canEdit: boolean; onClose: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<ExclusionValues>()
  const client = useQueryClient()
  const query = useQuery({
    queryKey: ['food-cost', 'exclusions'],
    queryFn: () => api.get<{ items: Exclusion[] }>('/api/v1/food-cost/exclusions'),
  })
  const mutation = useMutation({
    mutationFn: (action: Action) => action.type === 'restore'
      ? api.delete<void>(`/api/v1/food-cost/exclusions/${encodeURIComponent(action.code)}`)
      : api.put<unknown>(`/api/v1/food-cost/exclusions/${encodeURIComponent(action.values.product_code.trim())}`, {
        product_name: action.values.product_name?.trim() || null,
        note: action.values.note?.trim() || null,
      }),
    onSuccess: async (_, action) => {
      await client.invalidateQueries({ queryKey: ['food-cost'] })
      if (action.type === 'save') form.resetFields()
      message.success(action.type === 'save' ? 'บันทึกรายการยกเว้นแล้ว' : 'คืนรายการเข้า Food Cost แล้ว')
    },
  })

  return (
    <Modal open title="รายการยกเว้น Food Cost" width={900} footer={null} onCancel={onClose}>
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        <Alert type="info" showIcon title="มีผลทุกสาขาและทุกเดือนตามรหัสสินค้า"
          description="รายการที่ยกเว้นจะไม่แสดงและไม่รวมในยอดสรุป Food Cost สาขา สามารถคืนกลับได้ ไม่ลบยอดขาย POS และไม่เปลี่ยนการตัดสต็อก หากเป็นส่วนประกอบของ Set จะยังรวมในต้นทุน Set ตามเดิม" />
        {canEdit && (
          <Form<ExclusionValues> form={form} layout="vertical" initialValues={initialValues}
            onFinish={(values) => mutation.mutate({ type: 'save', values })}>
            <Space wrap align="start">
              <Form.Item name="product_code" label="รหัสสินค้า POS"
                rules={[{ required: true, whitespace: true, message: 'กรุณาระบุรหัสสินค้า' }]}>
                <Input maxLength={100} style={{ width: 180 }} />
              </Form.Item>
              <Form.Item name="product_name" label="ชื่อสินค้า">
                <Input maxLength={255} style={{ width: 240 }} />
              </Form.Item>
              <Form.Item name="note" label="เหตุผลที่ยกเว้น">
                <Input maxLength={500} style={{ width: 240 }} />
              </Form.Item>
            </Space>
            <Button type="primary" htmlType="submit" loading={mutation.isPending}>บันทึกยกเว้นจาก Food Cost</Button>
          </Form>
        )}
        <ErrorAlert error={query.error} />
        <ErrorAlert error={mutation.error} />
        <Table<Exclusion> rowKey="product_code" dataSource={query.data?.items ?? []}
          loading={query.isFetching} scroll={{ x: 750 }}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
          columns={[
            { title: 'รหัสสินค้า', dataIndex: 'product_code' },
            { title: 'ชื่อสินค้า', dataIndex: 'product_name' },
            { title: 'เหตุผล', dataIndex: 'note' },
            { title: 'แก้ไขโดย', dataIndex: 'updated_by' },
            { title: 'แก้ไขล่าสุด', dataIndex: 'updated_at', render: formatDateTime },
            ...(canEdit ? [{
              title: 'จัดการ', key: 'restore',
              render: (_: unknown, row: Exclusion) => (
                <Popconfirm title={`คืน ${row.product_code} เข้า Food Cost ทุกสาขาและทุกเดือน?`}
                  okText="คืนรายการ" cancelText="ยกเลิก" disabled={mutation.isPending}
                  onConfirm={() => mutation.mutate({ type: 'restore', code: row.product_code })}>
                  <Button size="small" disabled={mutation.isPending}>คืนรายการ</Button>
                </Popconfirm>
              ),
            }] : []),
          ]} />
      </Space>
    </Modal>
  )
}
