import { SaveOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Flex, Input, Segmented, Select, Space, Table, Tag, Typography } from 'antd'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDateTime, formatQuantity } from '../../lib/format'

const PATH = '/api/v1/stock-report/display-units'

interface DisplayUnitRow {
  material_code: string
  material_name: string | null
  base_unit: string | null
  order_unit: string | null
  in_order_from: boolean
  in_recipe: boolean
  display_unit: string | null
  updated_by: string | null
  updated_at: string | null
  units: { unit: string; factor: string }[]
}
type Filter = 'ALL' | 'SETTING' | 'PENDING' | 'RECIPE_ONLY'

export function DisplayUnitsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Record<string, string | null>>({})
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<Filter>('ALL')
  const query = useQuery({ queryKey: ['stock-display-units'], queryFn: () => api.get<DisplayUnitRow[]>(PATH) })
  const save = useMutation({
    mutationFn: () => api.put<{ saved: number }>(PATH, {
      items: Object.entries(pending).map(([material_code, display_unit]) => ({ material_code, display_unit })),
    }),
    onSuccess: async (result) => {
      setPending({})
      await queryClient.invalidateQueries({ queryKey: ['stock-display-units'] })
      await queryClient.invalidateQueries({ queryKey: ['stock-report'] })
      message.success(`บันทึกหน่วยแสดงผลแล้ว ${result.saved} รายการ`)
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  const current = (row: DisplayUnitRow) => (row.material_code in pending ? pending[row.material_code] : row.display_unit)
  const rows = useMemo(() => {
    const text = search.trim().toLowerCase()
    return (query.data ?? []).filter((row) => (filter === 'ALL'
      || (filter === 'SETTING' && row.display_unit) || (filter === 'PENDING' && row.material_code in pending)
      || (filter === 'RECIPE_ONLY' && !row.in_order_from))
      && (!text || row.material_code.toLowerCase().includes(text) || (row.material_name ?? '').toLowerCase().includes(text)))
  }, [query.data, search, filter, pending])
  const change = (row: DisplayUnitRow, unit: string | null) => setPending((items) => {
    const next = { ...items }
    if ((unit ?? null) === row.display_unit) delete next[row.material_code]
    else next[row.material_code] = unit ?? null
    return next
  })
  const count = Object.keys(pending).length
  const settingCount = (query.data ?? []).filter((row) => row.display_unit).length

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>Stock Display Unit</Typography.Title>
      <Alert type="info" showIcon message="หน่วยที่ใช้แสดงผลในรายงาน Stock Movement (กระทบยอด และ ขายเกินยอดคงเหลือ)"
        description="ระบบคำนวณด้วยหน่วยฐานเสมอ หน่วยที่เลือกใช้เพื่อแสดงผลเท่านั้น ถ้าไม่เลือกจะใช้หน่วยสั่งจาก Order From (ถ้าไม่มีใน Order From จะแสดงเป็นหน่วยฐาน) · ล้างค่าเพื่อกลับไปใช้ค่าเริ่มต้น · รายการรวมวัตถุดิบใน Order From และวัตถุดิบที่ใช้ในสูตรสาขา" />
      <Flex wrap gap="middle" align="center">
        <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อวัตถุดิบ" style={{ width: 260 }} onChange={(e) => setSearch(e.target.value)} />
        <Segmented<Filter> value={filter} onChange={setFilter} options={[
          { value: 'ALL', label: `ทั้งหมด (${query.data?.length ?? 0})` },
          { value: 'SETTING', label: `กำหนดเอง (${settingCount})` },
          { value: 'PENDING', label: `ยังไม่บันทึก (${count})` },
          { value: 'RECIPE_ONLY', label: `ไม่มีใน Order From (${(query.data ?? []).filter((row) => !row.in_order_from).length})` },
        ]} />
        <Button type="primary" icon={<SaveOutlined />} disabled={!count} loading={save.isPending} onClick={() => save.mutate()}>
          บันทึก ({count})
        </Button>
        <Button disabled={!count || save.isPending} onClick={() => setPending({})}>ยกเลิกการเปลี่ยนแปลง</Button>
      </Flex>
      {query.error && <ErrorAlert error={query.error} />}
      <Table<DisplayUnitRow> rowKey="material_code" size="small" loading={query.isLoading} dataSource={rows}
        pagination={{ defaultPageSize: 50, showSizeChanger: true }} columns={[
          { title: 'รหัส', dataIndex: 'material_code', width: 120 },
          { title: 'วัตถุดิบ', dataIndex: 'material_name' },
          { title: 'หน่วยฐาน', dataIndex: 'base_unit', width: 100, render: (value: string | null) => value ?? '-' },
          { title: 'หน่วยสั่ง (Order From)', dataIndex: 'order_unit', width: 150, render: (value: string | null) => value ?? '-' },
          { title: 'หน่วยแสดงผล', key: 'display', width: 260, render: (_, row) => (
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
