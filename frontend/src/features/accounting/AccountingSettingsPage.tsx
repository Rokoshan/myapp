import { SaveOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Flex, Input, Segmented, Select, Space, Table, Tabs, Tag, Typography } from 'antd'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDateTime, formatQuantity } from '../../lib/format'

const PATH = '/api/v1/accounting-invoices/settings'

interface SheetRow {
  category: string
  sheet_no: number | null
}
interface UnitRow {
  material_code: string
  material_name: string | null
  base_unit: string | null
  order_unit: string | null
  display_unit: string | null
  updated_by: string | null
  updated_at: string | null
  units: { unit: string; factor: string }[]
}
type Filter = 'ALL' | 'SETTING' | 'PENDING'

export function AccountingSettingsPage() {
  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>Accounting Invoice Settings</Typography.Title>
      <Tabs items={[
        { key: 'sheets', label: 'หมวดบัญชี → แผ่น', children: <SheetSettings /> },
        { key: 'units', label: 'หน่วยในใบแจ้งหนี้', children: <UnitSettings /> },
      ]} />
    </Space>
  )
}

function SheetSettings() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Record<string, number | null>>({})
  const query = useQuery({
    queryKey: ['accounting-sheet-settings'],
    queryFn: () => api.get<{ sheets: number[]; items: SheetRow[] }>(`${PATH}/sheets`),
  })
  const save = useMutation({
    mutationFn: () => api.put<{ saved: number }>(`${PATH}/sheets`, {
      items: Object.entries(pending).map(([category, sheet_no]) => ({ category, sheet_no })),
    }),
    onSuccess: async (result) => {
      setPending({})
      await queryClient.invalidateQueries({ queryKey: ['accounting-sheet-settings'] })
      message.success(`บันทึกแล้ว ${result.saved} หมวด`)
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const current = (row: SheetRow) => (row.category in pending ? pending[row.category] : row.sheet_no)
  const change = (row: SheetRow, sheet: number | null) => setPending((items) => {
    const next = { ...items }
    if (sheet === row.sheet_no) delete next[row.category]
    else next[row.category] = sheet
    return next
  })
  const count = Object.keys(pending).length

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Alert type="info" showIcon message="กำหนดว่าวัตถุดิบแต่ละหมวดบัญชี (accountingCategory ใน Ingredient) อยู่ในใบแจ้งหนี้แผ่นที่ 1-5"
        description="หลายหมวดอยู่แผ่นเดียวกันได้ · แผ่นที่ 6 เป็นค่าอุปกรณ์ห้องอาหารเสมอ · ถ้ามีวัตถุดิบในหมวดที่ยังไม่กำหนดแผ่น จะออกเอกสารของสาขานั้นไม่ได้" />
      <Flex gap="middle">
        <Button type="primary" icon={<SaveOutlined />} disabled={!count} loading={save.isPending} onClick={() => save.mutate()}>
          บันทึก ({count})
        </Button>
        <Button disabled={!count || save.isPending} onClick={() => setPending({})}>ยกเลิกการเปลี่ยนแปลง</Button>
      </Flex>
      {query.error && <ErrorAlert error={query.error} />}
      <Table<SheetRow> rowKey="category" size="small" loading={query.isLoading} dataSource={query.data?.items}
        pagination={false} style={{ maxWidth: 720 }} columns={[
          { title: 'หมวดบัญชี', dataIndex: 'category', render: (value: string) => value || <i>(ไม่มีหมวด)</i> },
          { title: 'แผ่น', key: 'sheet', width: 220, render: (_, row) => (
            <Select style={{ width: '100%' }} allowClear placeholder="ยังไม่กำหนด" value={current(row) ?? undefined}
              disabled={save.isPending} onChange={(value?: number) => change(row, value ?? null)}
              options={(query.data?.sheets ?? []).map((sheet) => ({ value: sheet, label: `แผ่นที่ ${sheet}` }))} />
          ) },
          { title: '', key: 'state', width: 110, render: (_, row) => (row.category in pending
            ? <Tag color="gold">ยังไม่บันทึก</Tag> : row.sheet_no ? null : <Tag color="red">ยังไม่กำหนด</Tag>) },
        ]} />
    </Space>
  )
}

function UnitSettings() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Record<string, string | null>>({})
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<Filter>('ALL')
  const query = useQuery({ queryKey: ['accounting-unit-settings'], queryFn: () => api.get<UnitRow[]>(`${PATH}/units`) })
  const save = useMutation({
    mutationFn: () => api.put<{ saved: number }>(`${PATH}/units`, {
      items: Object.entries(pending).map(([material_code, display_unit]) => ({ material_code, display_unit })),
    }),
    onSuccess: async (result) => {
      setPending({})
      await queryClient.invalidateQueries({ queryKey: ['accounting-unit-settings'] })
      message.success(`บันทึกหน่วยแล้ว ${result.saved} รายการ`)
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const current = (row: UnitRow) => (row.material_code in pending ? pending[row.material_code] : row.display_unit)
  const rows = useMemo(() => {
    const text = search.trim().toLowerCase()
    return (query.data ?? []).filter((row) => (filter === 'ALL' || (filter === 'SETTING' && row.display_unit)
      || (filter === 'PENDING' && row.material_code in pending))
      && (!text || row.material_code.toLowerCase().includes(text) || (row.material_name ?? '').toLowerCase().includes(text)))
  }, [query.data, search, filter, pending])
  const change = (row: UnitRow, unit: string | null) => setPending((items) => {
    const next = { ...items }
    if (unit === row.display_unit) delete next[row.material_code]
    else next[row.material_code] = unit
    return next
  })
  const count = Object.keys(pending).length

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Alert type="info" showIcon message="หน่วยที่แสดงในใบแจ้งหนี้ (แยกจาก Stock Display Unit)"
        description="ระบบแปลงทุกรายการเป็นหน่วยฐานก่อนรวมยอด แล้วจึงแสดงเป็นหน่วยที่เลือก ถ้าไม่เลือกจะใช้หน่วยสั่งจาก Order From (ถ้าไม่มีใช้หน่วยฐาน) · รายการคือวัตถุดิบในเอกสารรับสินค้า/โอนย้ายย้อนหลังประมาณ 13 เดือน" />
      <Flex wrap gap="middle" align="center">
        <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อวัตถุดิบ" style={{ width: 260 }} onChange={(e) => setSearch(e.target.value)} />
        <Segmented<Filter> value={filter} onChange={setFilter} options={[
          { value: 'ALL', label: `ทั้งหมด (${query.data?.length ?? 0})` },
          { value: 'SETTING', label: `กำหนดเอง (${(query.data ?? []).filter((row) => row.display_unit).length})` },
          { value: 'PENDING', label: `ยังไม่บันทึก (${count})` },
        ]} />
        <Button type="primary" icon={<SaveOutlined />} disabled={!count} loading={save.isPending} onClick={() => save.mutate()}>
          บันทึก ({count})
        </Button>
        <Button disabled={!count || save.isPending} onClick={() => setPending({})}>ยกเลิกการเปลี่ยนแปลง</Button>
      </Flex>
      {query.error && <ErrorAlert error={query.error} />}
      <Table<UnitRow> rowKey="material_code" size="small" loading={query.isLoading} dataSource={rows}
        pagination={{ defaultPageSize: 50, showSizeChanger: true }} columns={[
          { title: 'รหัส', dataIndex: 'material_code', width: 120 },
          { title: 'วัตถุดิบ', dataIndex: 'material_name' },
          { title: 'หน่วยฐาน', dataIndex: 'base_unit', width: 100, render: (value: string | null) => value ?? '-' },
          { title: 'หน่วยสั่ง (Order From)', dataIndex: 'order_unit', width: 150, render: (value: string | null) => value ?? '-' },
          { title: 'หน่วยในใบแจ้งหนี้', key: 'display', width: 260, render: (_, row) => (
            <Select style={{ width: '100%' }} allowClear disabled={!row.units.length || save.isPending}
              placeholder={row.units.length ? `ค่าเริ่มต้น: ${row.order_unit ?? row.base_unit ?? '-'}` : 'ไม่มีข้อมูลหน่วยใน Ingredient'}
              value={current(row) ?? undefined} onChange={(value?: string) => change(row, value ?? null)}
              options={row.units.map((unit) => ({
                value: unit.unit, label: `${unit.unit} (= ${formatQuantity(unit.factor)} ${row.base_unit ?? ''})`,
              }))} />
          ) },
          { title: '', key: 'state', width: 110, render: (_, row) => (row.material_code in pending
            ? <Tag color="gold">ยังไม่บันทึก</Tag> : row.display_unit ? <Tag color="blue">กำหนดเอง</Tag> : null) },
          { title: 'แก้ไขล่าสุด', key: 'updated', width: 180, render: (_, row) => (row.updated_by
            ? `${row.updated_by} · ${formatDateTime(row.updated_at)}` : '-') },
        ]} />
    </Space>
  )
}
