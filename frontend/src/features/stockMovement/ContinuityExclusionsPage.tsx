import { EyeInvisibleOutlined, EyeOutlined, SaveOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Flex, Input, Segmented, Select, Space, Switch, Table, Tag, Typography } from 'antd'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDateTime } from '../../lib/format'

const PATH = '/api/v1/stock-report/continuity-exclusions'

interface ExclusionRow {
  product_code: string
  product_name: string | null
  group_name: string
  department_name: string
  excluded: boolean
  updated_by: string | null
  updated_at: string | null
}
type Filter = 'ALL' | 'HIDDEN' | 'PENDING'

const unique = (values: string[]) => [...new Set(values)].sort((a, b) => a.localeCompare(b, 'th'))

export function ContinuityExclusionsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Record<string, boolean>>({})
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<Filter>('ALL')
  const [groups, setGroups] = useState<string[]>([])
  const [departments, setDepartments] = useState<string[]>([])
  const query = useQuery({ queryKey: ['stock-continuity-exclusions'], queryFn: () => api.get<ExclusionRow[]>(PATH) })
  const save = useMutation({
    mutationFn: () => api.put<{ saved: number }>(PATH, {
      items: Object.entries(pending).map(([product_code, excluded]) => ({ product_code, excluded })),
    }),
    onSuccess: async (result) => {
      setPending({})
      await queryClient.invalidateQueries({ queryKey: ['stock-continuity-exclusions'] })
      await queryClient.invalidateQueries({ queryKey: ['stock-report'] })
      message.success(`บันทึกแล้ว ${result.saved} รายการ`)
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  const data = useMemo(() => query.data ?? [], [query.data])
  const hidden = (row: ExclusionRow) => (row.product_code in pending ? pending[row.product_code] : row.excluded)
  const groupOptions = useMemo(() => unique(data.map((row) => row.group_name)), [data])
  const departmentOptions = useMemo(() => unique(data.filter((row) => !groups.length || groups.includes(row.group_name))
    .map((row) => row.department_name)), [data, groups])
  const rows = useMemo(() => {
    const text = search.trim().toLowerCase()
    return data.filter((row) => (filter === 'ALL'
      || (filter === 'HIDDEN' && (row.product_code in pending ? pending[row.product_code] : row.excluded))
      || (filter === 'PENDING' && row.product_code in pending))
      && (!groups.length || groups.includes(row.group_name))
      && (!departments.length || departments.includes(row.department_name))
      && (!text || row.product_code.toLowerCase().includes(text) || (row.product_name ?? '').toLowerCase().includes(text)))
  }, [data, search, filter, groups, departments, pending])
  const change = (items: ExclusionRow[], excluded: boolean) => setPending((current) => {
    const next = { ...current }
    for (const row of items) {
      if (excluded === row.excluded) delete next[row.product_code]
      else next[row.product_code] = excluded
    }
    return next
  })
  const changeGroups = (values: string[]) => {
    setGroups(values)
    setDepartments((current) => current.filter((department) => data.some((row) =>
      row.department_name === department && (!values.length || values.includes(row.group_name)))))
  }
  const count = Object.keys(pending).length
  const hiddenCount = data.filter(hidden).length

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>Sales Continuity</Typography.Title>
      <Alert type="info" showIcon message="รายการที่ไม่แสดงในรายงานความต่อเนื่องการขาย (Stock Movement)"
        description="รายการที่ซ่อนจะไม่ถูกนำไปทดสอบทางสถิติด้วย ใช้กับทุกสาขา · รายการสินค้ามาจาก snapshot สินค้าล่าสุด" />
      <Flex wrap gap="middle" align="center">
        <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อสินค้า" style={{ width: 240 }} onChange={(e) => setSearch(e.target.value)} />
        <Select mode="multiple" allowClear placeholder="กลุ่มสินค้า (ทั้งหมด)" style={{ minWidth: 200 }} value={groups}
          onChange={changeGroups} maxTagCount="responsive" aria-label="กลุ่มสินค้า"
          options={groupOptions.map((value) => ({ value, label: value }))} />
        <Select mode="multiple" allowClear placeholder="หมวด (ทั้งหมด)" style={{ minWidth: 220 }} value={departments}
          onChange={setDepartments} maxTagCount="responsive" aria-label="หมวดสินค้า"
          options={departmentOptions.map((value) => ({ value, label: value }))} />
        <Segmented<Filter> value={filter} onChange={setFilter} options={[
          { value: 'ALL', label: `ทั้งหมด (${data.length})` },
          { value: 'HIDDEN', label: `ไม่แสดง (${hiddenCount})` },
          { value: 'PENDING', label: `ยังไม่บันทึก (${count})` },
        ]} />
      </Flex>
      <Flex wrap gap="small" align="center">
        <Button icon={<EyeInvisibleOutlined />} disabled={!rows.length || save.isPending} onClick={() => change(rows, true)}>
          ไม่แสดงทั้งหมดที่กรอง ({rows.length})
        </Button>
        <Button icon={<EyeOutlined />} disabled={!rows.length || save.isPending} onClick={() => change(rows, false)}>
          แสดงทั้งหมดที่กรอง
        </Button>
        <Button type="primary" icon={<SaveOutlined />} disabled={!count} loading={save.isPending} onClick={() => save.mutate()}>
          บันทึก ({count})
        </Button>
        <Button disabled={!count || save.isPending} onClick={() => setPending({})}>ยกเลิกการเปลี่ยนแปลง</Button>
      </Flex>
      {query.error && <ErrorAlert error={query.error} />}
      <Table<ExclusionRow> rowKey="product_code" size="small" loading={query.isLoading} dataSource={rows}
        pagination={{ defaultPageSize: 50, showSizeChanger: true }} columns={[
          { title: 'รหัสสินค้า', dataIndex: 'product_code', width: 120 },
          { title: 'ชื่อสินค้า', dataIndex: 'product_name', render: (value: string | null) => value ?? '-' },
          { title: 'กลุ่ม', dataIndex: 'group_name', width: 140 },
          { title: 'หมวด', dataIndex: 'department_name', width: 160 },
          { title: 'แสดงในรายงาน', key: 'show', width: 130, align: 'center', render: (_, row) => (
            <Switch checked={!hidden(row)} disabled={save.isPending} aria-label={`แสดง ${row.product_code}`}
              onChange={(checked) => change([row], !checked)} />
          ) },
          { title: '', key: 'state', width: 110, render: (_, row) => (row.product_code in pending
            ? <Tag color="gold">ยังไม่บันทึก</Tag> : row.excluded ? <Tag>ไม่แสดง</Tag> : null) },
          { title: 'แก้ไขล่าสุด', key: 'updated', width: 180, render: (_, row) => (row.updated_by
            ? `${row.updated_by} · ${formatDateTime(row.updated_at)}` : '-') },
        ]} />
    </Space>
  )
}
