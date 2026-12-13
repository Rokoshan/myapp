import { MinusCircleOutlined, PlusOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Form, type FormInstance, Input, Modal, Popconfirm, Space, Table, Typography } from 'antd'
import { useEffect, useState } from 'react'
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
interface FormValues { items: ExclusionValues[] }
type Action = { type: 'save'; items: ExclusionValues[] } | { type: 'restore'; code: string }

const emptyRow: ExclusionValues = { product_code: '' }

function useDebounced(value: string, delay = 300) {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(timer)
  }, [value, delay])
  return debounced
}

// Fills the product name as soon as a code is typed (name stays editable).
function ProductNameLookup({ form, name }: { form: FormInstance<FormValues>; name: number }) {
  const code = (Form.useWatch(['items', name, 'product_code'], form) ?? '').trim()
  const debounced = useDebounced(code)
  const lookup = useQuery({
    queryKey: ['food-cost', 'exclusions', 'lookup', debounced],
    queryFn: () => api.get<{ product_name: string | null }>('/api/v1/food-cost/exclusions/lookup', { code: debounced }),
    enabled: !!debounced,
    staleTime: 5 * 60_000,
  })
  const found = lookup.data?.product_name
  useEffect(() => {
    if (debounced && debounced === code && lookup.isSuccess) {
      form.setFieldValue(['items', name, 'product_name'], found ?? undefined)
    }
  }, [form, name, debounced, code, lookup.isSuccess, found])
  if (!code || code !== debounced || lookup.isFetching) return null
  return lookup.isSuccess && !found
    ? <Typography.Text type="warning" style={{ fontSize: 12 }}>ไม่พบชื่อสินค้าของรหัสนี้</Typography.Text>
    : null
}

export function ExclusionsModal({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const client = useQueryClient()
  const query = useQuery({
    queryKey: ['food-cost', 'exclusions'],
    queryFn: () => api.get<{ items: Exclusion[] }>('/api/v1/food-cost/exclusions'),
  })
  const mutation = useMutation({
    mutationFn: (action: Action) => action.type === 'restore'
      ? api.delete<void>(`/api/v1/food-cost/exclusions/${encodeURIComponent(action.code)}`)
      : api.post<unknown>('/api/v1/food-cost/exclusions', {
        items: action.items.map((item) => ({
          product_code: item.product_code.trim(),
          product_name: item.product_name?.trim() || null,
          note: item.note?.trim() || null,
        })),
      }),
    onSuccess: async (_, action) => {
      await client.invalidateQueries({ queryKey: ['food-cost'] })
      if (action.type === 'save') form.resetFields()
      message.success(action.type === 'save'
        ? `บันทึกรายการยกเว้น ${action.items.length} รายการแล้ว` : 'คืนรายการเข้า Food Cost แล้ว')
    },
  })

  return (
    <Modal open title="รายการยกเว้น Food Cost" width={960} footer={null} onCancel={onClose}>
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        <Alert type="info" showIcon title="มีผลทุกสาขาและทุกเดือนตามรหัสสินค้า"
          description="รายการที่ยกเว้นจะไม่แสดงและไม่รวมในยอดสรุป Food Cost สาขา สามารถคืนกลับได้ ไม่ลบยอดขาย POS และไม่เปลี่ยนการตัดสต็อก หากเป็นส่วนประกอบของ Set จะยังรวมในต้นทุน Set ตามเดิม" />
        <Form<FormValues> form={form} layout="vertical" initialValues={{ items: [emptyRow] }}
          onFinish={(values) => mutation.mutate({ type: 'save', items: values.items })}>
          <Form.List name="items" rules={[{
            validator: async (_, items?: ExclusionValues[]) => {
              const codes = (items ?? []).map((item) => item?.product_code?.trim()).filter(Boolean)
              if (!codes.length) throw new Error('ต้องมีอย่างน้อย 1 รายการ')
              const duplicate = codes.find((code, index) => codes.indexOf(code) !== index)
              if (duplicate) throw new Error(`รหัสสินค้าซ้ำ: ${duplicate}`)
            },
          }]}>
            {(fields, { add, remove }, { errors }) => (
              <>
                {fields.map((field, index) => (
                  <Space key={field.key} align="start" wrap>
                    <Form.Item name={[field.name, 'product_code']} label={index === 0 ? 'รหัสสินค้า POS' : undefined}
                      rules={[{ required: true, whitespace: true, message: 'กรุณาระบุรหัสสินค้า' }]}
                      extra={<ProductNameLookup form={form} name={field.name} />}>
                      <Input maxLength={100} style={{ width: 180 }} />
                    </Form.Item>
                    <Form.Item name={[field.name, 'product_name']} label={index === 0 ? 'ชื่อสินค้า' : undefined}>
                      <Input maxLength={255} style={{ width: 260 }} />
                    </Form.Item>
                    <Form.Item name={[field.name, 'note']} label={index === 0 ? 'เหตุผลที่ยกเว้น' : undefined}>
                      <Input maxLength={500} style={{ width: 260 }} />
                    </Form.Item>
                    <Form.Item label={index === 0 ? ' ' : undefined}>
                      <Button type="text" icon={<MinusCircleOutlined />} disabled={fields.length === 1}
                        aria-label="ลบแถว" onClick={() => remove(field.name)} />
                    </Form.Item>
                  </Space>
                ))}
                <Form.ErrorList errors={errors} />
                <Space>
                  <Button icon={<PlusOutlined />} onClick={() => add(emptyRow)}>เพิ่มรายการ</Button>
                  <Button type="primary" htmlType="submit" loading={mutation.isPending}>
                    บันทึกทั้งหมด ({fields.length})
                  </Button>
                </Space>
              </>
            )}
          </Form.List>
        </Form>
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
            {
              title: 'จัดการ', key: 'restore',
              render: (_: unknown, row: Exclusion) => (
                <Popconfirm title={`คืน ${row.product_code} เข้า Food Cost ทุกสาขาและทุกเดือน?`}
                  okText="คืนรายการ" cancelText="ยกเลิก" disabled={mutation.isPending}
                  onConfirm={() => mutation.mutate({ type: 'restore', code: row.product_code })}>
                  <Button size="small" disabled={mutation.isPending}>คืนรายการ</Button>
                </Popconfirm>
              ),
            },
          ]} />
      </Space>
    </Modal>
  )
}
