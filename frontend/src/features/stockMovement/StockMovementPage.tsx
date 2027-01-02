import { useQuery } from '@tanstack/react-query'
import { Alert, Card, Collapse, DatePicker, Empty, Flex, Input, Segmented, Select, Space, Table, Tabs, Tag, Tooltip, Typography } from 'antd'
import thaiPickerLocale from 'antd/es/date-picker/locale/th_TH'
import type { ColumnsType } from 'antd/es/table'
import dayjs, { type Dayjs } from 'dayjs'
import buddhistEra from 'dayjs/plugin/buddhistEra'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatQuantity } from '../../lib/format'
import { orderFromColors, orderFromLabels, orderFromOrder } from './orderFrom'
import { MaterialLedgerModal } from './MaterialLedgerModal'
import { BalanceTab, ContinuityTab, type UnitMode } from './StockInsightTabs'

dayjs.extend(buddhistEra)

const buddhistPickerLocale = {
  ...thaiPickerLocale,
  lang: { ...thaiPickerLocale.lang, yearFormat: 'BBBB', cellYearFormat: 'BBBB', monthBeforeYear: true },
}
const PATH = '/api/v1/stock-report'
const FIRST_MONTH = dayjs('2026-12-01')

type Status = 'MATCH' | 'OVER' | 'SHORT' | 'UNRESOLVED'
type Quantity = 'opening' | 'receive_direct' | 'receive_transfer' | 'receive_purchase' | 'transfer_out' | 'waste'
  | 'sales_usage' | 'stockonly_usage' | 'expected_closing' | 'actual_closing' | 'difference'
type Tab = 'reconcile' | 'continuity' | 'balance'

interface Branch { code: string; name: string }
interface StockRow extends Record<Quantity, string> {
  material_code: string
  material_name: string | null
  base_unit: string | null
  difference_percent: string | null
  status: Status
  status_text: string
  issues: string[]
  display_unit: string | null
  display_source: 'SETTING' | 'ORDER_FROM'
  display: Record<Quantity, string> | null
  order_from: string
}
interface OutsideRow extends Partial<Record<Quantity, string>> {
  material_code: string
  material_name: string | null
  base_unit: string | null
  issues: string[]
}
interface ProductRow {
  product_code: string
  product_name: string | null
  sold_quantity: string
  status: 'NO_RECIPE' | 'PARTIAL'
}
interface StockReport {
  branch_name: string
  opening_date: string
  closing_date: string
  has_closing: boolean
  closing_source: 'actual' | 'mockup' | null
  template_dates: string[]
  tolerance_percent: string
  status_counts: Record<Status, number>
  rows: StockRow[]
  outside_template: OutsideRow[]
  products_without_recipe: { sales: ProductRow[]; stockonly: ProductRow[] }
}

const statusTag: Record<Status, { text: string; color: string }> = {
  MATCH: { text: 'ตรง', color: 'green' },
  OVER: { text: 'เกิน', color: 'blue' },
  SHORT: { text: 'ขาด', color: 'red' },
  UNRESOLVED: { text: 'ไม่สามารถสรุปได้', color: 'default' },
}
const statusOrder = Object.keys(statusTag) as Status[]
const inflows: [Quantity, string][] = [
  ['opening', 'ยกยอดต้นเดือน'], ['receive_direct', 'รับสินค้าตรง'],
  ['receive_transfer', 'รับจากโอนถ่าย'], ['receive_purchase', 'รับจากสั่งซื้อ'],
]
const outflows: [Quantity, string][] = [
  ['transfer_out', 'โอนออก'], ['waste', 'Waste'], ['sales_usage', 'ใช้จากการขาย'], ['stockonly_usage', 'ใช้ stockonly'],
]
const results: [Quantity, string][] = [
  ['expected_closing', 'คงเหลือตามคำนวณ'], ['actual_closing', 'ยกยอดเดือนถัดไป'], ['difference', 'ผลต่าง'],
]

const unitOf = (row: StockRow, mode: UnitMode) => (mode === 'display' && row.display ? row.display_unit : row.base_unit)
const valueOf = (row: StockRow, key: Quantity, mode: UnitMode) =>
  mode === 'display' && row.display ? row.display[key] : row[key]

export function StockMovementPage() {
  const [month, setMonth] = useState<Dayjs>(() => (dayjs().isBefore(FIRST_MONTH) ? FIRST_MONTH : dayjs().startOf('month')))
  const [branch, setBranch] = useState<string>()
  const [mode, setMode] = useState<UnitMode>('display')
  const [status, setStatus] = useState<Status | 'ALL'>('ALL')
  const [search, setSearch] = useState('')
  const [sources, setSources] = useState<string[]>([])
  const [tab, setTab] = useState<Tab>('reconcile')
  const [ledgerCode, setLedgerCode] = useState<string>()

  const branches = useQuery({ queryKey: ['stock-report', 'branches'], queryFn: () => api.get<Branch[]>(`${PATH}/branches`) })
  const branchKey = branch ?? branches.data?.[0]?.code
  const report = useQuery({
    queryKey: ['stock-report', month.year(), month.month() + 1, branchKey],
    queryFn: () => api.get<StockReport>(`${PATH}?year=${month.year()}&month=${month.month() + 1}&branch_key=${branchKey}`),
    enabled: !!branchKey,
  })

  const sourceCounts = useMemo(() => (report.data?.rows ?? []).reduce<Record<string, number>>(
    (counts, row) => ({ ...counts, [row.order_from]: (counts[row.order_from] ?? 0) + 1 }), {}), [report.data])
  const scoped = useMemo(() => {
    const text = search.trim().toLowerCase()
    return (report.data?.rows ?? []).filter((row) => (!sources.length || sources.includes(row.order_from))
      && (!text || row.material_code.toLowerCase().includes(text) || (row.material_name ?? '').toLowerCase().includes(text)))
  }, [report.data, sources, search])
  const statusCounts = useMemo(() => scoped.reduce<Partial<Record<Status, number>>>(
    (counts, row) => ({ ...counts, [row.status]: (counts[row.status] ?? 0) + 1 }), {}), [scoped])
  const rows = useMemo(() => scoped.filter((row) => status === 'ALL' || row.status === status), [scoped, status])

  const byText = (a: string | null, b: string | null) => (a ?? '').localeCompare(b ?? '', 'th')
  const byNumber = (a: string | null, b: string | null) =>
    (a == null ? -Infinity : Number(a)) - (b == null ? -Infinity : Number(b))
  const quantityColumn = ([key, title]: [Quantity, string], strong = false): ColumnsType<StockRow>[number] => ({
    title, key, align: 'right', width: 110,
    sorter: (a, b) => byNumber(valueOf(a, key, mode), valueOf(b, key, mode)),
    render: (_, row) => {
      const value = valueOf(row, key, mode)
      const negative = key === 'difference' && Number(value) < 0
      return <Typography.Text strong={strong} type={negative ? 'danger' : undefined}>{formatQuantity(value)}</Typography.Text>
    },
  })
  const columns: ColumnsType<StockRow> = [
    { title: 'รหัส', dataIndex: 'material_code', fixed: 'left', width: 110, sorter: (a, b) => byText(a.material_code, b.material_code),
      render: (value: string) => <Typography.Link onClick={() => setLedgerCode(value)}>{value}</Typography.Link> },
    { title: 'วัตถุดิบ', dataIndex: 'material_name', fixed: 'left', width: 200, sorter: (a, b) => byText(a.material_name, b.material_name) },
    { title: 'Order From', dataIndex: 'order_from', width: 130,
      sorter: (a, b) => orderFromOrder.indexOf(a.order_from) - orderFromOrder.indexOf(b.order_from),
      render: (value: string) => <Tag color={orderFromColors[value]}>{orderFromLabels[value] ?? value}</Tag> },
    { title: 'หน่วย', key: 'unit', width: 90, render: (_, row) => (
      <Space size={4}>
        {unitOf(row, mode) ?? '-'}
        {mode === 'display' && !row.display && <Tooltip title="แปลงเป็นหน่วยแสดงผลไม่ได้ จึงแสดงเป็นหน่วยฐาน"><Tag color="orange">ฐาน</Tag></Tooltip>}
      </Space>
    ) },
    { title: 'รับเข้า (+)', children: inflows.map((item) => quantityColumn(item)) },
    { title: 'ใช้ออก (−)', children: outflows.map((item) => quantityColumn(item)) },
    { title: 'สรุป', children: [
      ...results.map((item) => quantityColumn(item, true)),
      { title: '%', dataIndex: 'difference_percent', align: 'right', width: 80,
        sorter: (a, b) => byNumber(a.difference_percent, b.difference_percent),
        render: (value: string | null) => (value == null ? '-' : `${Number(value).toFixed(2)}%`) },
    ] },
    { title: 'สถานะ', dataIndex: 'status', width: 130, fixed: 'right',
      sorter: (a, b) => statusOrder.indexOf(a.status) - statusOrder.indexOf(b.status),
      render: (value: Status) => <Tag color={statusTag[value].color}>{statusTag[value].text}</Tag> },
    { title: 'หมายเหตุ', dataIndex: 'issues', width: 240,
      render: (issues: string[]) => issues.map((text) => <div key={text}><Typography.Text type="warning">{text}</Typography.Text></div>) },
  ]

  const data = report.data
  const products = [...(data?.products_without_recipe.sales ?? []).map((row) => ({ ...row, source: 'ขาย' })),
    ...(data?.products_without_recipe.stockonly ?? []).map((row) => ({ ...row, source: 'stockonly' }))]

  const reconcileTab = (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Text type="secondary">
        (ยกยอดต้นเดือน + รับสินค้าตรง + รับจากโอนถ่าย + รับจากสั่งซื้อ) − (โอนออก + Waste + ใช้จากการขาย + ใช้ stockonly)
        = คงเหลือตามคำนวณ เทียบกับใบยกยอดของเดือนถัดไป · คำนวณด้วยหน่วยฐานทั้งหมด
      </Typography.Text>
      {report.error && <ErrorAlert error={report.error} />}
        {data && (
          <>
            {!data.has_closing && (
              <Alert type="warning" showIcon message={`ยังไม่มีใบยกยอดสินค้าวันที่ ${formatDate(data.closing_date)}`}
                description="ยกยอดเดือนถัดไปจึงเป็น 0 ผลต่างแสดงตามคำนวณ และทุกรายการมีสถานะ ไม่สามารถสรุปได้" />
            )}
            <Typography.Text type="secondary">
              {data.branch_name} · {formatDate(data.opening_date)} – {formatDate(data.closing_date)} ·
              Template {data.template_dates.map(formatDate).join(', ') || '-'} · ยอมรับผลต่าง ±{formatQuantity(data.tolerance_percent)}%
            </Typography.Text>
            <Select mode="multiple" allowClear placeholder="แหล่งสั่ง Order From (ทั้งหมด)" style={{ minWidth: 300, maxWidth: 600 }}
              value={sources} onChange={setSources} aria-label="แหล่งสั่ง Order From"
              options={Object.keys(sourceCounts).sort((a, b) => orderFromOrder.indexOf(a) - orderFromOrder.indexOf(b))
                .map((value) => ({ value, label: `${orderFromLabels[value] ?? value} (${sourceCounts[value]})` }))} />
            <Segmented<Status | 'ALL'> value={status} onChange={setStatus} options={[
              { value: 'ALL', label: `ทั้งหมด (${scoped.length})` },
              ...statusOrder.map((key) => ({ value: key, label: `${statusTag[key].text} (${statusCounts[key] ?? 0})` })),
            ]} />
          </>
        )}
        <Table<StockRow> rowKey="material_code" size="small" bordered loading={report.isFetching} dataSource={rows}
          title={data?.closing_source === 'mockup' ? () => (
            <Flex justify="end">
              <Tooltip title={`ยังไม่มีใบยกยอดสินค้าวันที่ ${formatDate(data.closing_date)} ยกยอดเดือนถัดไปจึงใช้ยอดนับสต็อกเบื้องต้น`}>
                <Tag color="purple" style={{ marginInlineEnd: 0 }}>Mock Up Ending</Tag>
              </Tooltip>
            </Flex>
          ) : undefined}
          columns={columns} scroll={{ x: 2130 }} sticky={{ offsetHeader: 0 }} pagination={{ defaultPageSize: 50, showSizeChanger: true }}
          locale={{ emptyText: <Empty description={branchKey ? 'ไม่มีข้อมูล' : 'เลือกสาขา'} /> }} />
        {data && (
          <Collapse items={[
            { key: 'outside', label: `วัตถุดิบที่เคลื่อนไหวแต่ไม่อยู่ใน Template (${data.outside_template.length})`, children: (
              <Table<OutsideRow> rowKey="material_code" size="small" dataSource={data.outside_template} pagination={false}
                scroll={{ x: 1400 }} columns={[
                  { title: 'รหัส', dataIndex: 'material_code', width: 110,
                    render: (value: string) => <Typography.Link onClick={() => setLedgerCode(value)}>{value}</Typography.Link> },
                  { title: 'วัตถุดิบ', dataIndex: 'material_name', width: 200 },
                  { title: 'หน่วยฐาน', dataIndex: 'base_unit', width: 90 },
                  ...[...inflows, ...outflows, results[1]].map(([key, title]) => ({
                    title, key, align: 'right' as const, width: 100, render: (_: unknown, row: OutsideRow) => formatQuantity(row[key] ?? null),
                  })),
                  { title: 'หมายเหตุ', dataIndex: 'issues', render: (issues: string[]) => issues.join(', ') },
                ]} />
            ) },
            { key: 'products', label: `สินค้าที่ขาย / stockonly แต่ไม่มีสูตร (${products.length})`, children: (
              <Table rowKey={(row) => `${row.source}-${row.product_code}`} size="small" dataSource={products} pagination={false} columns={[
                { title: 'ที่มา', dataIndex: 'source', width: 100 },
                { title: 'รหัสสินค้า', dataIndex: 'product_code', width: 130 },
                { title: 'ชื่อสินค้า', dataIndex: 'product_name' },
                { title: 'จำนวนขาย', dataIndex: 'sold_quantity', align: 'right', width: 100, render: (value: string) => formatQuantity(value) },
                { title: 'สถานะ', dataIndex: 'status', width: 160,
                  render: (value: ProductRow['status']) => (value === 'NO_RECIPE' ? <Tag color="red">ไม่มีสูตร</Tag> : <Tag color="gold">ไม่มีสูตรบางวัน</Tag>) },
              ]} />
            ) },
          ]} />
        )}
    </Space>
  )

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>Stock Movement</Typography.Title>
      <Card size="small">
        <Flex wrap gap="middle" align="center">
          <DatePicker picker="month" allowClear={false} value={month} locale={buddhistPickerLocale} format="MMMM BBBB"
            disabledDate={(day) => day.isBefore(FIRST_MONTH, 'month')} onChange={(value) => value && setMonth(value.startOf('month'))} />
          <Select style={{ minWidth: 220 }} placeholder="เลือกสาขา" loading={branches.isLoading} value={branchKey}
            showSearch optionFilterProp="label" onChange={setBranch}
            options={(branches.data ?? []).map((item) => ({ value: item.code, label: `${item.code} · ${item.name}` }))} />
          <Segmented<UnitMode> value={mode} onChange={setMode} disabled={tab === 'continuity'}
            options={[{ value: 'display', label: 'หน่วยแสดงผล (สั่ง)' }, { value: 'base', label: 'หน่วยฐาน' }]} />
          <Input.Search allowClear placeholder={tab === 'continuity' ? 'ค้นหารหัส / ชื่อสินค้า' : 'ค้นหารหัส / ชื่อวัตถุดิบ'} style={{ width: 240 }} onChange={(e) => setSearch(e.target.value)} />
        </Flex>
      </Card>
      {branches.error && <ErrorAlert error={branches.error} />}
      {branches.data && !branches.data.length && <Alert type="warning" showIcon message="ยังไม่ได้รับสิทธิ์ดูสาขาใด กรุณาติดต่อผู้ดูแลระบบ" />}
      <Tabs activeKey={tab} onChange={(key) => setTab(key as Tab)} items={[
        { key: 'reconcile', label: 'สรุปยอดคงเหลือ', children: reconcileTab },
        { key: 'continuity', label: 'ความต่อเนื่องการขาย',
          children: <ContinuityTab year={month.year()} month={month.month() + 1} branchKey={branchKey} search={search} mode={mode} /> },
        { key: 'balance', label: 'ขายเกินยอดคงเหลือ',
          children: <BalanceTab year={month.year()} month={month.month() + 1} branchKey={branchKey} search={search} mode={mode} /> },
      ]} />
      {ledgerCode && (
        <MaterialLedgerModal key={`${ledgerCode}-${branchKey}-${month.format('YYYY-MM')}`} year={month.year()}
          month={month.month() + 1} branchKey={branchKey} materialCode={ledgerCode} mode={mode}
          onClose={() => setLedgerCode(undefined)} />
      )}
    </Space>
  )
}
