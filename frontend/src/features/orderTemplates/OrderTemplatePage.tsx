import {
  DeleteOutlined, DownloadOutlined, MinusCircleOutlined, PlusOutlined, SaveOutlined, UploadOutlined,
} from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, App, Button, Card, Form, type FormInstance, Input, Modal, Popconfirm, Segmented, Select, Space, Table, Tabs,
  Tag, Typography, Upload,
} from 'antd'
import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDateTime } from '../../lib/format'

type OrderFrom = 'ck' | 'store' | 'market' | 'weekly' | 'supplier'
interface SyncState { orderfrom: OrderFrom; item_count: number; checked_at: string; changed_at: string }
interface TemplateItem {
  orderfrom: OrderFrom
  material_code: string
  material_name: string | null
  material_unit: string | null
  pos_document_id: number | null
  line_no: number | null
  source: 'POS' | 'MANUAL'
  note: string | null
  first_seen_at: string
  updated_by: string | null
  updated_at: string
}
interface Material {
  material_code: string
  material_name: string | null
  material_unit: string | null
  orderfrom: OrderFrom | null
  orderfrom_status: 'SELECTED' | 'SINGLE' | 'UNRESOLVED' | 'MANUAL'
  orderfrom_count: number
  orderfrom_options: string
  selected_orderfrom: OrderFrom | null
  selected_by: string | null
  selected_at: string | null
}
interface Overview { pos_orderfroms: OrderFrom[]; sync: SyncState[]; items: TemplateItem[]; materials: Material[] }
interface Change {
  id: number
  orderfrom: OrderFrom
  material_code: string
  change_type: 'ADDED' | 'REMOVED' | 'UPDATED'
  old_name: string | null
  new_name: string | null
  old_unit: string | null
  new_unit: string | null
  changed_by: string | null
  changed_at: string
}
interface SupplierValues { material_code: string; material_name?: string; material_unit?: string; note?: string }
interface FormValues { items: SupplierValues[] }
interface UnresolvedMaterial {
  material_code: string
  material_name: string | null
  material_unit: string | null
  orderfrom_count: number
  orderfrom_options: string | null
}

const PATH = '/api/v1/order-templates'
const LABELS: Record<OrderFrom, string> = {
  ck: 'CK (ครัวกลาง)', store: 'Store', market: 'Market', weekly: 'Weekly', supplier: 'Supplier',
}
const COLORS: Record<OrderFrom, string> = { ck: 'blue', store: 'cyan', market: 'green', weekly: 'purple', supplier: 'orange' }
const CHANGE_COLORS = { ADDED: 'green', REMOVED: 'red', UPDATED: 'gold' }
const emptyRow: SupplierValues = { material_code: '' }

const orderFromTag = (value: OrderFrom) => <Tag key={value} color={COLORS[value]}>{LABELS[value] ?? value}</Tag>
const options = (material: Material) => material.orderfrom_options.split(',') as OrderFrom[]

function useDebounced(value: string, delay = 300) {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(timer)
  }, [value, delay])
  return debounced
}

// Fills name and unit as soon as a code is typed (both stay editable).
function MaterialLookup({ form, name }: { form: FormInstance<FormValues>; name: number }) {
  const code = (Form.useWatch(['items', name, 'material_code'], form) ?? '').trim()
  const debounced = useDebounced(code)
  const lookup = useQuery({
    queryKey: ['order-templates', 'lookup', debounced],
    queryFn: () => api.get<{ material_name: string | null; material_unit: string | null }>(`${PATH}/lookup`, { code: debounced }),
    enabled: !!debounced,
    staleTime: 5 * 60_000,
  })
  const found = lookup.data
  useEffect(() => {
    if (debounced && debounced === code && found?.material_name) {
      form.setFieldValue(['items', name, 'material_name'], found.material_name)
      form.setFieldValue(['items', name, 'material_unit'], found.material_unit ?? undefined)
    }
  }, [form, name, debounced, code, found])
  if (!code || code !== debounced || lookup.isFetching) return null
  return lookup.isSuccess && !found?.material_name
    ? <Typography.Text type="warning" style={{ fontSize: 12 }}>ไม่พบรหัสนี้ในระบบ · กรอกชื่อเองได้</Typography.Text>
    : null
}

function SupplierTab({ items }: { items: TemplateItem[] }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [form] = Form.useForm<FormValues>()
  const save = useMutation({
    mutationFn: (rows: SupplierValues[]) => api.post<{ added: number; updated: number }>(`${PATH}/supplier`, {
      items: rows.map((row) => ({
        material_code: row.material_code.trim(), material_name: row.material_name?.trim() ?? '',
        material_unit: row.material_unit?.trim() ?? '', note: row.note?.trim() ?? '',
      })),
    }),
    onSuccess: async (result) => {
      await client.invalidateQueries({ queryKey: ['order-templates'] })
      form.resetFields()
      message.success(`บันทึกแล้ว · เพิ่ม ${result.added} · แก้ไข ${result.updated} รายการ`)
    },
  })
  const remove = useMutation({
    mutationFn: (code: string) => api.delete<void>(`${PATH}/supplier/${encodeURIComponent(code)}`),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['order-templates'] })
      message.success('ลบรายการ Supplier แล้ว')
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  return (
    <Space orientation="vertical" size={16} style={{ width: '100%' }}>
      <Form<FormValues> form={form} layout="vertical" initialValues={{ items: [emptyRow] }}
        onFinish={(values) => save.mutate(values.items)}>
        <Form.List name="items" rules={[{
          validator: async (_, rows?: SupplierValues[]) => {
            const codes = (rows ?? []).map((row) => row?.material_code?.trim()).filter(Boolean)
            if (!codes.length) throw new Error('ต้องมีอย่างน้อย 1 รายการ')
            const duplicate = codes.find((code, index) => codes.indexOf(code) !== index)
            if (duplicate) throw new Error(`รหัสวัตถุดิบซ้ำ: ${duplicate}`)
          },
        }]}>
          {(fields, { add, remove: removeRow }, { errors }) => (
            <>
              {fields.map((field, index) => (
                <Space key={field.key} align="start" wrap>
                  <Form.Item name={[field.name, 'material_code']} label={index === 0 ? 'รหัสวัตถุดิบ' : undefined}
                    rules={[{ required: true, whitespace: true, message: 'กรุณาระบุรหัส' }]}
                    extra={<MaterialLookup form={form} name={field.name} />}>
                    <Input maxLength={100} style={{ width: 160 }} />
                  </Form.Item>
                  <Form.Item name={[field.name, 'material_name']} label={index === 0 ? 'ชื่อวัตถุดิบ' : undefined}>
                    <Input maxLength={255} style={{ width: 260 }} />
                  </Form.Item>
                  <Form.Item name={[field.name, 'material_unit']} label={index === 0 ? 'หน่วย' : undefined}>
                    <Input maxLength={50} style={{ width: 110 }} />
                  </Form.Item>
                  <Form.Item name={[field.name, 'note']} label={index === 0 ? 'หมายเหตุ / ชื่อ Supplier' : undefined}>
                    <Input maxLength={500} style={{ width: 240 }} />
                  </Form.Item>
                  <Form.Item label={index === 0 ? ' ' : undefined}>
                    <Button type="text" icon={<MinusCircleOutlined />} disabled={fields.length === 1}
                      aria-label="ลบแถว" onClick={() => removeRow(field.name)} />
                  </Form.Item>
                </Space>
              ))}
              <Form.ErrorList errors={errors} />
              <Space>
                <Button icon={<PlusOutlined />} onClick={() => add(emptyRow)}>เพิ่มรายการ</Button>
                <Button type="primary" htmlType="submit" loading={save.isPending}>บันทึกทั้งหมด ({fields.length})</Button>
              </Space>
            </>
          )}
        </Form.List>
      </Form>
      <ErrorAlert error={save.error} />
      <Table<TemplateItem> rowKey="material_code" dataSource={items} size="small" scroll={{ x: 900 }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
        columns={[
          { title: 'รหัส', dataIndex: 'material_code', sorter: (a, b) => a.material_code.localeCompare(b.material_code) },
          { title: 'ชื่อวัตถุดิบ', dataIndex: 'material_name' },
          { title: 'หน่วย', dataIndex: 'material_unit' },
          { title: 'หมายเหตุ', dataIndex: 'note' },
          { title: 'แก้ไขโดย', dataIndex: 'updated_by' },
          { title: 'แก้ไขล่าสุด', dataIndex: 'updated_at', render: formatDateTime },
          {
            title: '', key: 'delete', align: 'right',
            render: (_, row) => (
              <Popconfirm title={`ลบ ${row.material_code} ออกจาก Supplier?`} okText="ลบ" cancelText="ยกเลิก"
                onConfirm={() => remove.mutate(row.material_code)}>
                <Button size="small" danger icon={<DeleteOutlined />} aria-label="ลบ"
                  loading={remove.isPending && remove.variables === row.material_code} />
              </Popconfirm>
            ),
          },
        ]} />
    </Space>
  )
}

function MaterialsTab({ materials }: { materials: Material[] }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [filter, setFilter] = useState<'all' | 'multi' | 'unresolved'>('unresolved')
  const [search, setSearch] = useState('')
  const choose = useMutation({
    mutationFn: ({ code, orderfrom }: { code: string; orderfrom: OrderFrom | null }) => orderfrom
      ? api.put<unknown>(`${PATH}/sources/${encodeURIComponent(code)}`, { orderfrom })
      : api.delete<void>(`${PATH}/sources/${encodeURIComponent(code)}`),
    onSuccess: async (_, { code, orderfrom }) => {
      await client.invalidateQueries({ queryKey: ['order-templates'] })
      message.success(orderfrom ? `${code} สั่งจาก ${LABELS[orderfrom]}` : `ยกเลิกการเลือกของ ${code} แล้ว`)
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const manual = useMutation({
    mutationFn: ({ code, orderfrom }: { code: string; orderfrom: OrderFrom | null }) => orderfrom
      ? api.put<unknown>(`${PATH}/manual-sources/${encodeURIComponent(code)}`, { orderfrom })
      : api.delete<void>(`${PATH}/manual-sources/${encodeURIComponent(code)}`),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: ['order-templates'] }),
        client.invalidateQueries({ queryKey: ['withdrawal-report'] }),
      ])
      message.success('บันทึกแหล่งสั่งแล้ว')
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const multi = materials.filter((m) => m.orderfrom_count > 1)
  const unresolved = materials.filter((m) => m.orderfrom_status === 'UNRESOLVED')
  const text = search.trim().toLowerCase()
  const rows = (filter === 'all' ? materials : filter === 'multi' ? multi : unresolved).filter((m) => !text
    || m.material_code.toLowerCase().includes(text) || (m.material_name ?? '').toLowerCase().includes(text))

  return (
    <Space orientation="vertical" size={16} style={{ width: '100%' }}>
      {unresolved.length > 0 && <Alert type="warning" showIcon
        title={`มี ${unresolved.length} วัตถุดิบที่อยู่หลาย Template และยังไม่ได้เลือกแหล่งสั่ง (orderfrom ว่าง)`} />}
      <Space wrap>
        <Segmented value={filter} onChange={setFilter} options={[
          { value: 'unresolved', label: `ยังไม่เลือก (${unresolved.length})` },
          { value: 'multi', label: `อยู่หลาย Template (${multi.length})` },
          { value: 'all', label: `ทั้งหมด (${materials.length})` },
        ]} />
        <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อ" style={{ width: 240 }}
          onChange={(event) => setSearch(event.target.value)} />
      </Space>
      <Table<Material> rowKey="material_code" dataSource={rows} size="small" scroll={{ x: 900 }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
        columns={[
          { title: 'รหัส', dataIndex: 'material_code', sorter: (a, b) => a.material_code.localeCompare(b.material_code) },
          { title: 'ชื่อวัตถุดิบ', dataIndex: 'material_name' },
          { title: 'หน่วย', dataIndex: 'material_unit' },
          { title: 'อยู่ใน Template', key: 'options', render: (_, row) => row.orderfrom_status === 'MANUAL'
            ? <Typography.Text type="secondary">กำหนดเอง (ไม่มี Template)</Typography.Text>
            : options(row).map(orderFromTag) },
          {
            title: 'สั่งจาก (orderfrom)', key: 'orderfrom', width: 220,
            render: (_, row) => row.orderfrom_status === 'MANUAL'
              ? <Select<OrderFrom> style={{ width: 190 }} allowClear value={row.orderfrom ?? undefined}
                  disabled={manual.isPending} options={Object.entries(LABELS).map(([value, label]) => ({ value, label }))}
                  onChange={(value) => manual.mutate({ code: row.material_code, orderfrom: value ?? null })} />
              : row.orderfrom_count > 1
              ? <Select<OrderFrom> style={{ width: 190 }} allowClear placeholder="เลือกแหล่งสั่ง"
                  status={row.orderfrom_status === 'UNRESOLVED' ? 'warning' : undefined}
                  value={row.orderfrom ?? undefined} disabled={choose.isPending}
                  options={options(row).map((value) => ({ value, label: LABELS[value] ?? value }))}
                  onChange={(value) => choose.mutate({ code: row.material_code, orderfrom: value ?? null })} />
              : row.orderfrom && orderFromTag(row.orderfrom),
          },
          {
            title: 'เลือกโดย', key: 'selected',
            render: (_, row) => row.orderfrom_status === 'SELECTED' || row.orderfrom_status === 'MANUAL'
              ? <small>{row.selected_by} · {formatDateTime(row.selected_at)}</small>
              : row.selected_orderfrom
                ? <Typography.Text type="warning" style={{ fontSize: 12 }}>
                    เคยเลือก {LABELS[row.selected_orderfrom]} แต่ Template นั้นไม่มีรายการนี้แล้ว
                  </Typography.Text>
                : null,
          },
        ]} />
    </Space>
  )
}

interface ImportRow {
  row: number
  material_code: string | null
  material_name: string | null
  orderfrom: string
  errors: string[]
}
interface ImportResult { items: ImportRow[]; valid: number; invalid: number }

function UnresolvedTab() {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [search, setSearch] = useState('')
  const [pending, setPending] = useState<Record<string, OrderFrom>>({})
  const [imported, setImported] = useState<ImportResult | null>(null)
  const query = useQuery({
    queryKey: ['order-templates', 'unresolved'],
    queryFn: () => api.get<{ items: UnresolvedMaterial[] }>(`${PATH}/unresolved`),
  })
  const save = useMutation({
    mutationFn: (items: { material_code: string; orderfrom: OrderFrom }[]) =>
      api.post<{ saved: number }>(`${PATH}/unresolved/assign`, { items }),
    onSuccess: async (result) => {
      setPending({})
      await Promise.all([
        client.invalidateQueries({ queryKey: ['order-templates'] }),
        client.invalidateQueries({ queryKey: ['withdrawal-report'] }),
      ])
      message.success(`บันทึกแหล่งสั่งแล้ว ${result.saved} รายการ`)
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const template = useMutation({
    mutationFn: () => api.download(`${PATH}/unresolved/template.xlsx`, 'order_from_template.xlsx'),
    onError: (error) => message.error(errorMessage(error)),
  })
  const upload = useMutation({
    mutationFn: (file: File) => api.upload<ImportResult>(`${PATH}/unresolved/import`, file),
    onSuccess: setImported,
    onError: (error) => message.error(errorMessage(error)),
  })
  const applyImport = () => {
    const valid = (imported?.items ?? []).filter((row) => !row.errors.length && row.material_code)
    setPending((current) => ({
      ...current,
      ...Object.fromEntries(valid.map((row) => [row.material_code as string, row.orderfrom as OrderFrom])),
    }))
    setImported(null)
    message.info(`นำเข้า ${valid.length} รายการ กดบันทึกเพื่อยืนยัน`)
  }
  const items = query.data?.items ?? []
  const choices = Object.entries(pending).filter(([code]) => items.some((row) => row.material_code === code))
  const text = search.trim().toLowerCase()
  const rows = items.filter((row) => !text || row.material_code.toLowerCase().includes(text)
    || (row.material_name ?? '').toLowerCase().includes(text))
  return (
    <Space orientation="vertical" size={16} style={{ width: '100%' }}>
      <Alert type="info" showIcon title="วัตถุดิบในเอกสารปีนี้ที่ยังระบุแหล่งสั่งไม่ได้"
        description="เลือกแหล่งสั่งหรือ Import จาก Template แล้วกดบันทึกครั้งเดียว ใบยกยอดแสดงเฉพาะวัตถุดิบใน Template นับสต็อกของเดือนก่อนหน้า แยกครัวกลางและสาขา การกำหนดแหล่งสั่งมีผลตั้งแต่เดือนปัจจุบัน" />
      <Space wrap>
        <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อ" style={{ width: 260 }}
          onChange={(event) => setSearch(event.target.value)} />
        <Button icon={<DownloadOutlined />} loading={template.isPending} onClick={() => template.mutate()}>
          ดาวน์โหลด Template
        </Button>
        <Upload accept=".xlsx" showUploadList={false} disabled={upload.isPending}
          beforeUpload={(file) => { upload.mutate(file); return false }}>
          <Button icon={<UploadOutlined />} loading={upload.isPending}>Import ด้วย Template</Button>
        </Upload>
        <Button type="primary" icon={<SaveOutlined />} disabled={!choices.length} loading={save.isPending}
          onClick={() => save.mutate(choices.map(([material_code, orderfrom]) => ({ material_code, orderfrom })))}>
          บันทึก ({choices.length})
        </Button>
        <Button disabled={!choices.length || save.isPending} onClick={() => setPending({})}>ล้างที่เลือก</Button>
      </Space>
      <ErrorAlert error={query.error} />
      <Table<UnresolvedMaterial> rowKey="material_code" dataSource={rows} loading={query.isFetching}
        size="small" scroll={{ x: 700 }} pagination={{ pageSize: 50, hideOnSinglePage: true }}
        columns={[
          { title: 'รหัส', dataIndex: 'material_code' },
          { title: 'ชื่อวัตถุดิบ', dataIndex: 'material_name' },
          { title: 'หน่วย', dataIndex: 'material_unit' },
          { title: 'แหล่งสั่ง', render: (_, row) => {
            const available = row.orderfrom_count ? (row.orderfrom_options ?? '').split(',') : Object.keys(LABELS)
            return <Select<OrderFrom> placeholder="เลือกแหล่งสั่ง" style={{ width: 200 }} allowClear
              disabled={save.isPending} value={pending[row.material_code]}
              options={available.map((value) => ({ value, label: LABELS[value as OrderFrom] ?? value }))}
              onChange={(orderfrom) => setPending((current) => {
                const next = { ...current }
                if (orderfrom) next[row.material_code] = orderfrom
                else delete next[row.material_code]
                return next
              })} />
          } },
          { title: '', key: 'pending', width: 90,
            render: (_, row) => pending[row.material_code] && <Tag color="gold">ยังไม่บันทึก</Tag> },
        ]} />
      <Modal open={!!imported} title="ผลการ Import Template" width={760} onCancel={() => setImported(null)}
        okText={`นำ ${imported?.valid ?? 0} รายการไปใส่ในตาราง`} okButtonProps={{ disabled: !imported?.valid }}
        onOk={applyImport}>
        <Space orientation="vertical" style={{ width: '100%' }}>
          <Typography.Text>
            ถูกต้อง {imported?.valid ?? 0} รายการ · ผิดพลาด {imported?.invalid ?? 0} รายการ
            (แถวที่ orderfrom ว่างจะถูกข้าม)
          </Typography.Text>
          <Table<ImportRow> rowKey="row" size="small" dataSource={imported?.items ?? []}
            pagination={{ pageSize: 20, hideOnSinglePage: true }} scroll={{ x: 640 }}
            columns={[
              { title: 'แถว', dataIndex: 'row', width: 60 },
              { title: 'รหัส', dataIndex: 'material_code' },
              { title: 'ชื่อวัตถุดิบ', dataIndex: 'material_name' },
              { title: 'แหล่งสั่ง', dataIndex: 'orderfrom',
                render: (value: string) => LABELS[value as OrderFrom] ?? value },
              { title: 'ผล', key: 'errors', render: (_, row) => row.errors.length
                ? <Typography.Text type="danger">{row.errors.join(', ')}</Typography.Text>
                : <Tag color="green">ถูกต้อง</Tag> },
            ]} />
        </Space>
      </Modal>
    </Space>
  )
}

function ChangesTab() {
  const query = useQuery({
    queryKey: ['order-templates', 'changes'],
    queryFn: () => api.get<{ items: Change[] }>(`${PATH}/changes`, { limit: 500 }),
  })
  const pair = (before: string | null, after: string | null) => before === after || before === null
    ? after : after === null ? before : `${before} → ${after}`
  return (
    <>
      <ErrorAlert error={query.error} />
      <Table<Change> rowKey="id" dataSource={query.data?.items ?? []} loading={query.isFetching} size="small"
        scroll={{ x: 900 }} pagination={{ pageSize: 50, hideOnSinglePage: true }}
        columns={[
          { title: 'เวลา', dataIndex: 'changed_at', render: formatDateTime },
          { title: 'Template', dataIndex: 'orderfrom', render: orderFromTag },
          { title: 'รหัส', dataIndex: 'material_code' },
          { title: 'การเปลี่ยนแปลง', dataIndex: 'change_type', render: (value: Change['change_type']) => <Tag color={CHANGE_COLORS[value]}>{value}</Tag> },
          { title: 'ชื่อ', key: 'name', render: (_, row) => pair(row.old_name, row.new_name) },
          { title: 'หน่วย', key: 'unit', render: (_, row) => pair(row.old_unit, row.new_unit) },
          { title: 'โดย', dataIndex: 'changed_by' },
        ]} />
    </>
  )
}

function TemplateTable({ items }: { items: TemplateItem[] }) {
  return (
    <Table<TemplateItem> rowKey="material_code" dataSource={items} size="small" scroll={{ x: 800 }}
      pagination={{ pageSize: 50, hideOnSinglePage: true }}
      columns={[
        { title: 'ลำดับ', dataIndex: 'line_no', width: 70 },
        { title: 'รหัส', dataIndex: 'material_code' },
        { title: 'ชื่อวัตถุดิบ', dataIndex: 'material_name' },
        { title: 'หน่วย', dataIndex: 'material_unit' },
        { title: 'เอกสาร POS', dataIndex: 'pos_document_id' },
        { title: 'พบครั้งแรก', dataIndex: 'first_seen_at', render: formatDateTime },
      ]} />
  )
}

export function OrderTemplatePage() {
  const query = useQuery({ queryKey: ['order-templates', 'overview'], queryFn: () => api.get<Overview>(PATH) })
  const data = query.data
  const byTemplate = useMemo(() => {
    const groups: Partial<Record<OrderFrom, TemplateItem[]>> = {}
    for (const item of data?.items ?? []) (groups[item.orderfrom] ??= []).push(item)
    return groups
  }, [data])
  const sync = new Map((data?.sync ?? []).map((state) => [state.orderfrom, state]))

  return (
    <>
      <section className="page-heading"><div className="eyebrow">ORDER TEMPLATES · ADMIN</div><h1>แหล่งสั่งวัตถุดิบ</h1>
        <p>CK / Store / Market / Weekly ดึงจาก POS ทุกวัน (บันทึกเฉพาะเมื่อมีการเปลี่ยนแปลง) · Supplier กำหนดเอง ·
          วัตถุดิบที่อยู่หลาย Template ให้เลือกแหล่งสั่ง</p></section>
      <ErrorAlert error={query.error} />
      <Card loading={query.isLoading} style={{ marginBottom: 16 }}>
        <Space wrap size={24}>
          {(data?.pos_orderfroms ?? []).map((orderfrom) => {
            const state = sync.get(orderfrom)
            return (
              <Space key={orderfrom} orientation="vertical" size={0}>
                {orderFromTag(orderfrom)}
                {state
                  ? <small>{state.item_count} รายการ · ตรวจล่าสุด {formatDateTime(state.checked_at)}<br />
                    เปลี่ยนแปลงล่าสุด {formatDateTime(state.changed_at)}</small>
                  : <Typography.Text type="secondary" style={{ fontSize: 12 }}>ยังไม่เคยดึงข้อมูล</Typography.Text>}
              </Space>
            )
          })}
          <Space orientation="vertical" size={0}>
            {orderFromTag('supplier')}
            <small>{byTemplate.supplier?.length ?? 0} รายการ · กำหนดเอง</small>
          </Space>
        </Space>
      </Card>
      {data && (
        <Card>
          <Tabs items={[
            { key: 'unresolved', label: 'ยังไม่ระบุแหล่งสั่งจากเอกสาร', children: <UnresolvedTab /> },
            { key: 'materials', label: 'สรุปแหล่งสั่ง', children: <MaterialsTab materials={data.materials} /> },
            ...data.pos_orderfroms.map((orderfrom) => ({
              key: orderfrom, label: `${LABELS[orderfrom]} (${byTemplate[orderfrom]?.length ?? 0})`,
              children: <TemplateTable items={byTemplate[orderfrom] ?? []} />,
            })),
            { key: 'supplier', label: `Supplier (${byTemplate.supplier?.length ?? 0})`, children: <SupplierTab items={byTemplate.supplier ?? []} /> },
            { key: 'changes', label: 'ประวัติการเปลี่ยนแปลง', children: <ChangesTab /> },
          ]} />
        </Card>
      )}
    </>
  )
}
