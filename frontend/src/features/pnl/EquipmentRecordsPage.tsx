import { DeleteOutlined, EditOutlined, PlusOutlined, SaveOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, App, Button, Card, Checkbox, DatePicker, Flex, Input, InputNumber, Modal, Popconfirm, Select, Space, Table,
  Tag, Typography,
} from 'antd'
import dayjs from 'dayjs'
import { useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDate, formatMoney } from '../../lib/format'

const PATH = '/api/v1/pnl-equipment'
const VAT = 1.07
const UNIT_MAX_LENGTH = 25

interface Branch {
  branchkey: string
  name: string
}
interface EquipmentRow {
  id: number
  branchkey: string
  entry_date: string
  item_name: string
  quantity: string
  unit: string | null
  unit_price: string
  total: string
  has_vat: number | boolean
  note: string | null
  net_amount: string
  created_by: string | null
  updated_by: string | null
}
interface Draft {
  key: number
  item_name: string
  quantity: number | null
  unit: string
  unit_price: number | null
  total: number | null
  has_vat: boolean
}
interface EditState extends Draft {
  id: number
  branchkey: string
  entry_date: dayjs.Dayjs
}

const round2 = (value: number) => Math.round(value * 100) / 100
const net = (total: number | null, hasVat: boolean) => (total == null ? null : round2(hasVat ? total / VAT : total))
const money = (value: number | null) => formatMoney(value == null ? null : value.toFixed(2))
let nextKey = 1
const emptyDraft = (): Draft => ({
  key: nextKey++, item_name: '', quantity: 1, unit: '', unit_price: null, total: null, has_vat: true,
})
const complete = (row: Draft) => row.item_name.trim() && row.quantity && row.quantity > 0 && row.total != null

// Price or quantity changes recompute the total; the total stays editable for receipts with rounding.
function withChange<T extends Draft>(row: T, change: Partial<Draft>): T {
  const next = { ...row, ...change }
  if (('quantity' in change || 'unit_price' in change) && next.quantity != null && next.unit_price != null) {
    next.total = round2(next.quantity * next.unit_price)
  }
  return next
}

function itemPayload(row: Draft) {
  return {
    item_name: row.item_name.trim(), quantity: row.quantity, unit: row.unit.trim() || null, unit_price: row.unit_price ?? 0,
    total: row.total, has_vat: row.has_vat,
  }
}

export function EquipmentRecordsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [month, setMonth] = useState(() => dayjs().startOf('month'))
  const [filter, setFilter] = useState<string | undefined>()
  const [branch, setBranch] = useState<string | undefined>()
  const [entryDate, setEntryDate] = useState(() => dayjs())
  const [drafts, setDrafts] = useState<Draft[]>(() => [emptyDraft()])
  const [editing, setEditing] = useState<EditState | null>(null)

  const queryKey = ['pnl-equipment', month.year(), month.month() + 1, filter ?? '']
  const query = useQuery({
    queryKey,
    queryFn: () => api.get<{ branches: Branch[]; items: EquipmentRow[] }>(PATH, {
      year: month.year(), month: month.month() + 1, branchkey: filter,
    }),
  })
  const branches = query.data?.branches ?? []
  const branchName = (key: string) => branches.find((b) => b.branchkey === key)?.name ?? key
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['pnl-equipment'] })

  const create = useMutation({
    mutationFn: () => api.post<{ ids: number[] }>(PATH, {
      branchkey: branch, entry_date: entryDate.format('YYYY-MM-DD'), items: drafts.filter(complete).map(itemPayload),
    }),
    onSuccess: async (result) => {
      message.success(`บันทึกแล้ว ${result.ids.length} รายการ`)
      setDrafts([emptyDraft()])
      setMonth(entryDate.startOf('month'))
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const update = useMutation({
    mutationFn: (row: EditState) => api.put(`${PATH}/${row.id}`, {
      branchkey: row.branchkey, entry_date: row.entry_date.format('YYYY-MM-DD'), ...itemPayload(row),
    }),
    onSuccess: async () => {
      message.success('แก้ไขแล้ว')
      setEditing(null)
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const remove = useMutation({
    mutationFn: (id: number) => api.delete(`${PATH}/${id}`),
    onSuccess: async () => {
      message.success('ลบแล้ว')
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  const ready = drafts.filter(complete)
  const incomplete = drafts.some((row) => !complete(row) && (row.item_name.trim() || row.unit.trim() || row.total != null))
  const draftTotal = ready.reduce((sum, row) => sum + (row.total ?? 0), 0)
  const draftNet = ready.reduce((sum, row) => sum + (net(row.total, row.has_vat) ?? 0), 0)
  const setDraft = (key: number, change: Partial<Draft>) =>
    setDrafts((rows) => rows.map((row) => (row.key === key ? withChange(row, change) : row)))
  const items = query.data?.items ?? []
  const monthTotal = items.reduce((sum, row) => sum + Number(row.total), 0)
  const monthNet = items.reduce((sum, row) => sum + Number(row.net_amount), 0)

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>ค่าอุปกรณ์ห้องอาหาร</Typography.Title>
      <Alert type="info" showIcon message="บันทึกค่าอุปกรณ์ห้องอาหารที่ไม่มีในระบบจัดซื้อ (เฉพาะ Admin)"
        description={'ยอดรวม = ยอดตามใบเสร็จ · ติ๊ก "มี VAT" เมื่อยอดรวมนี้รวม VAT 7% แล้ว · P&L ใช้ยอดก่อน VAT '
          + '(ยอดรวม ÷ 1.07 สำหรับแถวที่มี VAT) ในบรรทัด "ค่าใช้จ่ายในการขาย (อุปกรณ์ห้องอาหาร)" ของสาขาและเดือนตามวันที่'} />

      <Card title="เพิ่มรายการ" size="small">
        <Space direction="vertical" style={{ width: '100%' }}>
          <Flex wrap gap="middle" align="center">
            <Select placeholder="เลือกสาขา" style={{ width: 240 }} value={branch} onChange={setBranch} aria-label="สาขา"
              options={branches.map((b) => ({ value: b.branchkey, label: b.name }))} />
            <DatePicker aria-label="วันที่" value={entryDate} format="DD/MM/YYYY" allowClear={false}
              onChange={(value) => value && setEntryDate(value)} />
          </Flex>
          <Table<Draft> rowKey="key" size="small" pagination={false} scroll={{ x: 1050 }} dataSource={drafts} columns={[
            { title: 'ชื่อรายการ', key: 'name', render: (_, row) => (
              <Input value={row.item_name} maxLength={255} aria-label="ชื่อรายการ" placeholder="เช่น แก้วน้ำ, จาน"
                onChange={(e) => setDraft(row.key, { item_name: e.target.value })} />) },
            { title: 'จำนวน', key: 'qty', width: 110, render: (_, row) => (
              <InputNumber value={row.quantity} min={0} step={1} precision={3} aria-label="จำนวน" style={{ width: '100%' }}
                onChange={(value) => setDraft(row.key, { quantity: value })} />) },
            { title: 'หน่วย', key: 'unit', width: 120, render: (_, row) => (
              <Input value={row.unit} maxLength={UNIT_MAX_LENGTH} aria-label="หน่วย" placeholder="เช่น ชิ้น"
                onChange={(e) => setDraft(row.key, { unit: e.target.value })} />) },
            { title: 'ราคาต่อหน่วย', key: 'price', width: 140, render: (_, row) => (
              <InputNumber value={row.unit_price} min={0} precision={2} aria-label="ราคาต่อหน่วย" style={{ width: '100%' }}
                onChange={(value) => setDraft(row.key, { unit_price: value })} />) },
            { title: 'ยอดรวม', key: 'total', width: 150, render: (_, row) => (
              <InputNumber value={row.total} min={0} precision={2} aria-label="ยอดรวม" style={{ width: '100%' }}
                onChange={(value) => setDraft(row.key, { total: value })} />) },
            { title: 'มี VAT', key: 'vat', width: 80, align: 'center', render: (_, row) => (
              <Checkbox checked={row.has_vat} aria-label="มี VAT"
                onChange={(e) => setDraft(row.key, { has_vat: e.target.checked })} />) },
            { title: 'ยอดก่อน VAT', key: 'net', width: 130, align: 'right',
              render: (_, row) => money(net(row.total, row.has_vat)) },
            { title: '', key: 'remove', width: 50, render: (_, row) => (
              <Button type="text" danger icon={<DeleteOutlined />} aria-label="ลบแถว" disabled={drafts.length === 1}
                onClick={() => setDrafts((rows) => rows.filter((r) => r.key !== row.key))} />) },
          ]} />
          <Flex wrap gap="small" align="center">
            <Button icon={<PlusOutlined />} onClick={() => setDrafts((rows) => [...rows, emptyDraft()])}>เพิ่มแถว</Button>
            <Button type="primary" icon={<SaveOutlined />} loading={create.isPending}
              disabled={!branch || !ready.length || incomplete} onClick={() => create.mutate()}>
              บันทึก ({ready.length})
            </Button>
            <Typography.Text>ยอดรวม {money(draftTotal)} · ก่อน VAT {money(draftNet)} บาท</Typography.Text>
            {incomplete && <Typography.Text type="warning">กรอกชื่อ จำนวน และยอดรวมให้ครบทุกแถว</Typography.Text>}
          </Flex>
        </Space>
      </Card>

      <Card size="small" title="รายการที่บันทึกแล้ว" extra={
        <Flex gap="small" wrap>
          <DatePicker picker="month" aria-label="เดือน" value={month} format="MM/YYYY" allowClear={false}
            onChange={(value) => value && setMonth(value.startOf('month'))} />
          <Select allowClear placeholder="ทุกสาขา" style={{ width: 200 }} value={filter} onChange={setFilter}
            aria-label="กรองสาขา" options={branches.map((b) => ({ value: b.branchkey, label: b.name }))} />
        </Flex>}>
        {query.error && <ErrorAlert error={query.error} />}
        <Table<EquipmentRow> rowKey="id" size="small" loading={query.isLoading} dataSource={items}
          scroll={{ x: 1110 }}
          pagination={{ defaultPageSize: 50, showSizeChanger: true }}
          summary={() => items.length ? (
            <Table.Summary.Row>
              <Table.Summary.Cell index={0} colSpan={6}><b>รวมทั้งเดือน</b></Table.Summary.Cell>
              <Table.Summary.Cell index={6} align="right"><b>{money(monthTotal)}</b></Table.Summary.Cell>
              <Table.Summary.Cell index={7} />
              <Table.Summary.Cell index={8} align="right"><b>{money(monthNet)}</b></Table.Summary.Cell>
              <Table.Summary.Cell index={9} colSpan={2} />
            </Table.Summary.Row>
          ) : null}
          columns={[
            { title: 'วันที่', dataIndex: 'entry_date', width: 110, render: (value: string) => formatDate(value) },
            { title: 'สาขา', dataIndex: 'branchkey', width: 160, render: branchName },
            { title: 'รายการ', dataIndex: 'item_name' },
            { title: 'จำนวน', dataIndex: 'quantity', width: 90, align: 'right', render: (v: string) => Number(v).toLocaleString() },
            { title: 'หน่วย', dataIndex: 'unit', width: 100, render: (value: string | null) => value ?? '-' },
            { title: 'ราคาต่อหน่วย', dataIndex: 'unit_price', width: 120, align: 'right', render: formatMoney },
            { title: 'ยอดรวม', dataIndex: 'total', width: 120, align: 'right', render: formatMoney },
            { title: 'VAT', dataIndex: 'has_vat', width: 80, align: 'center',
              render: (v: number | boolean) => (v ? <Tag color="blue">มี VAT</Tag> : <Tag>ไม่มี</Tag>) },
            { title: 'ยอดก่อน VAT', dataIndex: 'net_amount', width: 120, align: 'right', render: formatMoney },
            { title: 'บันทึกโดย', key: 'by', width: 110, render: (_, row) => row.updated_by ?? row.created_by ?? '-' },
            { title: '', key: 'actions', width: 90, render: (_, row) => (
              <Space size={0}>
                <Button type="text" icon={<EditOutlined />} aria-label="แก้ไข" onClick={() => setEditing({
                  key: 0, id: row.id, branchkey: row.branchkey, entry_date: dayjs(row.entry_date), item_name: row.item_name,
                  quantity: Number(row.quantity), unit: row.unit ?? '', unit_price: Number(row.unit_price), total: Number(row.total),
                  has_vat: !!row.has_vat,
                })} />
                <Popconfirm title="ลบรายการนี้?" okText="ลบ" cancelText="ยกเลิก" onConfirm={() => remove.mutate(row.id)}>
                  <Button type="text" danger icon={<DeleteOutlined />} aria-label="ลบ" />
                </Popconfirm>
              </Space>
            ) },
          ]} />
      </Card>

      <Modal open={!!editing} title="แก้ไขรายการ" okText="บันทึก" cancelText="ยกเลิก" confirmLoading={update.isPending}
        okButtonProps={{ disabled: !editing || !complete(editing) }}
        onOk={() => editing && update.mutate(editing)} onCancel={() => setEditing(null)}>
        {editing && (
          <Space direction="vertical" style={{ width: '100%' }}>
            <Select style={{ width: '100%' }} value={editing.branchkey} aria-label="สาขา"
              options={branches.map((b) => ({ value: b.branchkey, label: b.name }))}
              onChange={(value) => setEditing({ ...editing, branchkey: value })} />
            <DatePicker style={{ width: '100%' }} aria-label="วันที่" value={editing.entry_date} format="DD/MM/YYYY"
              allowClear={false} onChange={(value) => value && setEditing({ ...editing, entry_date: value })} />
            <Input value={editing.item_name} maxLength={255} aria-label="ชื่อรายการ"
              onChange={(e) => setEditing(withChange(editing, { item_name: e.target.value }))} />
            <Input value={editing.unit} maxLength={UNIT_MAX_LENGTH} aria-label="หน่วย" addonBefore="หน่วย" placeholder="เช่น ชิ้น"
              onChange={(e) => setEditing(withChange(editing, { unit: e.target.value }))} />
            <Flex gap="small">
              <InputNumber addonBefore="จำนวน" value={editing.quantity} min={0} precision={3}
                onChange={(value) => setEditing(withChange(editing, { quantity: value }))} />
              <InputNumber addonBefore="ราคา" value={editing.unit_price} min={0} precision={2}
                onChange={(value) => setEditing(withChange(editing, { unit_price: value }))} />
            </Flex>
            <Flex gap="small" align="center">
              <InputNumber addonBefore="ยอดรวม" value={editing.total} min={0} precision={2}
                onChange={(value) => setEditing(withChange(editing, { total: value }))} />
              <Checkbox checked={editing.has_vat}
                onChange={(e) => setEditing({ ...editing, has_vat: e.target.checked })}>มี VAT</Checkbox>
            </Flex>
            <Typography.Text type="secondary">ยอดก่อน VAT: {money(net(editing.total, editing.has_vat))} บาท</Typography.Text>
          </Space>
        )}
      </Modal>
    </Space>
  )
}
