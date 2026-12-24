import { SettingOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { Alert, Empty, Flex, Segmented, Select, Space, Table, Tag, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { api } from '../../api/client'
import { useUser } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatQuantity } from '../../lib/format'

const PATH = '/api/v1/stock-report'

export type UnitMode = 'display' | 'base'
interface Props { year: number; month: number; branchKey?: string; search: string; mode: UnitMode }

type Pattern = 'EVERY_DAY' | 'INTERMITTENT' | 'LATE_START' | 'STOPPED' | 'RARE'
interface ContinuityProduct {
  product_code: string
  product_name: string | null
  group_name: string
  department_name: string
  sold_days: number
  bill_days: number
  total_quantity: string
  average_per_sold_day: string
  longest_gap_days: number
  longest_gap_start: string | null
  head_gap_days: number
  tail_gap_days: number
  last_sold: string
  pattern: Pattern
  pattern_text: string
  flagged: boolean
  reasons: string[]
  p_value: number | null
  note: string | null
  daily: (string | null)[]
}
interface ContinuityReport {
  branch_name: string
  days: string[]
  bill_days: string[]
  missing_days: string[]
  excluded_count: number
  flagged_count: number
  pattern_counts: Record<Pattern, number>
  fdr_percent: number
  min_tested_days: number
  products: ContinuityProduct[]
}

type Cause = 'SHORT' | 'NO_RECEIPT' | 'NEVER_RECEIVED' | 'UNKNOWN_OPENING' | 'UNCONVERTIBLE' | 'OK'
interface BalanceDay { day: string; received: string; out: string; used: string; balance: string }
interface BalanceRow {
  material_code: string
  material_name: string | null
  base_unit: string | null
  display_unit: string | null
  display_factor: string | null
  order_from: string
  opening: string
  opening_known: boolean
  received: string
  out: string
  used: string
  closing: string
  minimum: string
  first_negative: string | null
  cause: Cause
  cause_text: string
  issues: string[]
  daily: BalanceDay[]
}
interface BalanceReport {
  branch_name: string
  opening_date: string
  last_day: string | null
  cause_counts: Record<Cause, number>
  rows: BalanceRow[]
}

const patternColor: Record<Pattern, string> = {
  EVERY_DAY: 'green', INTERMITTENT: 'blue', LATE_START: 'purple', STOPPED: 'volcano', RARE: 'default',
}
const patternText: Record<Pattern, string> = {
  EVERY_DAY: 'ขายทุกวัน', INTERMITTENT: 'ขายเป็นช่วงๆ', LATE_START: 'เริ่มขายกลางเดือน',
  STOPPED: 'ไม่ได้ขายช่วงท้ายเดือน', RARE: 'ขายนานๆ ครั้ง',
}
const causeTag: Record<Cause, { text: string; color: string; help: string }> = {
  SHORT: { text: 'ขายเกินยอดคงเหลือ', color: 'red',
    help: 'ยอดคงเหลือในระบบติดลบระหว่างเดือน: รับเข้าไม่ครบ / ซื้อนอกระบบ / สูตรใช้ปริมาณมากเกินจริง' },
  NO_RECEIPT: { text: 'ไม่มียอดยกมาและไม่มีใบรับ', color: 'magenta', help: 'อยู่ใน Template แต่ยอดยกมาเป็น 0 และไม่มีใบรับในเดือนนี้' },
  NEVER_RECEIVED: { text: 'รหัสในสูตรไม่เคยรับเข้าสาขา', color: 'orange',
    help: 'สาขาไม่เคยรับรหัสนี้ ส่วนใหญ่สูตรใช้รหัสที่ต่างจากรหัสที่รับเข้าจริง' },
  UNKNOWN_OPENING: { text: 'ไม่ทราบยอดยกมา', color: 'gold', help: 'ไม่อยู่ใน Template ของเดือนก่อน จึงไม่มียอดยกมาให้เทียบ' },
  UNCONVERTIBLE: { text: 'แปลงหน่วยไม่ได้', color: 'default', help: 'มีเอกสารหรือสูตรที่แปลงเป็นหน่วยฐานไม่ได้ ยอดจึงไม่ครบ' },
  OK: { text: 'ปกติ', color: 'green', help: 'ยอดคงเหลือไม่ติดลบเกินหนึ่งหน่วยสั่ง' },
}

const matches = (text: string, ...values: (string | null)[]) =>
  !text || values.some((value) => (value ?? '').toLowerCase().includes(text))
const unique = (values: string[]) => [...new Set(values)].sort((a, b) => a.localeCompare(b, 'th'))
const countBy = <T,>(rows: T[], key: (row: T) => string) =>
  rows.reduce<Record<string, number>>((counts, row) => ({ ...counts, [key(row)]: (counts[key(row)] ?? 0) + 1 }), {})

const orderFromLabels: Record<string, string> = {
  ck: 'CK (ครัวกลาง)', store: 'Store', market: 'Market', weekly: 'Weekly', supplier: 'Supplier',
  unresolved: 'ยังไม่ระบุแหล่งสั่ง', none: 'ไม่มีใน Order From',
}
const orderFromColors: Record<string, string> = {
  ck: 'blue', store: 'cyan', market: 'green', weekly: 'purple', supplier: 'orange', unresolved: 'gold', none: 'default',
}
const orderFromOrder = Object.keys(orderFromLabels)

function SettingsHint({ to, children }: { to: string; children: React.ReactNode }) {
  const user = useUser()
  return user?.admin ? <Link to={to}><SettingOutlined /> {children}</Link> : null
}

function Heatmap({ days, daily, billDays }: { days: string[]; daily: (string | null)[]; billDays: Set<string> }) {
  const max = Math.max(0, ...daily.map((value) => Number(value ?? 0)))
  return (
    <div style={{ display: 'flex', gap: 2 }} aria-label="ยอดขายรายวัน">
      {days.map((day, index) => {
        const value = daily[index]
        const noData = !billDays.has(day)
        const quantity = Number(value ?? 0)
        const style: React.CSSProperties = noData
          ? { background: 'repeating-linear-gradient(45deg, #d9d9d9 0 2px, transparent 2px 4px)' }
          : quantity > 0
            ? { background: `rgba(22, 119, 255, ${0.25 + 0.75 * (quantity / (max || 1))})` }
            : { background: '#fff1f0', border: '1px solid #ffa39e' }
        return (
          <Tooltip key={day} title={`${formatDate(day)}: ${noData ? 'ไม่มีข้อมูลการขาย' : `${formatQuantity(value)} ชิ้น`}`}>
            <div style={{ width: 14, height: 18, borderRadius: 2, boxSizing: 'border-box', ...style }} />
          </Tooltip>
        )
      })}
    </div>
  )
}

export function ContinuityTab({ year, month, branchKey, search }: Props) {
  const [filter, setFilter] = useState<Pattern | 'ALL' | 'FLAGGED'>('ALL')
  const [groups, setGroups] = useState<string[]>([])
  const [departments, setDepartments] = useState<string[]>([])
  const report = useQuery({
    queryKey: ['stock-report', 'continuity', year, month, branchKey],
    queryFn: () => api.get<ContinuityReport>(`${PATH}/continuity?year=${year}&month=${month}&branch_key=${branchKey}`),
    enabled: !!branchKey,
  })
  const data = report.data
  const billDays = useMemo(() => new Set(data?.bill_days ?? []), [data])
  const groupOptions = useMemo(() => unique((data?.products ?? []).map((row) => row.group_name)), [data])
  const departmentOptions = useMemo(() => unique((data?.products ?? [])
    .filter((row) => !groups.length || groups.includes(row.group_name)).map((row) => row.department_name)), [data, groups])
  const scoped = useMemo(() => {
    const text = search.trim().toLowerCase()
    return (data?.products ?? []).filter((row) => (!groups.length || groups.includes(row.group_name))
      && (!departments.length || departments.includes(row.department_name))
      && matches(text, row.product_code, row.product_name))
  }, [data, groups, departments, search])
  const rows = useMemo(() => scoped.filter((row) => filter === 'ALL'
    || (filter === 'FLAGGED' ? row.flagged : row.pattern === filter)), [scoped, filter])
  const patternCounts = useMemo(() => countBy(scoped, (row) => row.pattern), [scoped])
  const changeGroups = (values: string[]) => {
    setGroups(values)
    setDepartments((current) => current.filter((department) => (data?.products ?? []).some((row) =>
      row.department_name === department && (!values.length || values.includes(row.group_name)))))
  }

  const columns: ColumnsType<ContinuityProduct> = [
    { title: 'รหัสสินค้า', dataIndex: 'product_code', fixed: 'left', width: 110 },
    { title: 'ชื่อสินค้า', dataIndex: 'product_name', fixed: 'left', width: 200 },
    { title: 'กลุ่ม / หมวด', key: 'group', width: 150, render: (_, row) => (
      <Typography.Text type="secondary">{row.group_name} / {row.department_name}</Typography.Text>
    ) },
    { title: 'รูปแบบ', dataIndex: 'pattern', width: 170, render: (value: Pattern, row) => (
      <Space size={4} wrap>
        <Tag color={patternColor[value]}>{row.pattern_text}</Tag>
        {row.flagged && <Tag color="red">ควรตรวจสอบ</Tag>}
      </Space>
    ) },
    { title: 'วันที่ขาย', key: 'sold', width: 90, align: 'right', render: (_, row) => `${row.sold_days}/${row.bill_days}`,
      sorter: (a, b) => a.sold_days - b.sold_days },
    { title: 'ยอดรวม', dataIndex: 'total_quantity', width: 90, align: 'right', render: formatQuantity,
      sorter: (a, b) => Number(a.total_quantity) - Number(b.total_quantity) },
    { title: 'เฉลี่ย/วันที่ขาย', dataIndex: 'average_per_sold_day', width: 110, align: 'right', render: formatQuantity },
    { title: 'ช่วงไม่ขายนานสุด', key: 'gap', width: 140, render: (_, row) => (row.longest_gap_days
      ? `${row.longest_gap_days} วัน (ตั้งแต่ ${dayjs(row.longest_gap_start).format('DD/MM')})` : '-'),
    sorter: (a, b) => a.longest_gap_days - b.longest_gap_days },
    { title: 'ขายล่าสุด', dataIndex: 'last_sold', width: 100, render: formatDate },
    { title: 'ยอดขายรายวัน', key: 'heatmap', width: (data?.days.length ?? 31) * 16 + 16,
      render: (_, row) => <Heatmap days={data?.days ?? []} daily={row.daily} billDays={billDays} /> },
    { title: 'ข้อสังเกต', key: 'reasons', width: 220, render: (_, row) => (row.flagged
      ? <Typography.Text type="danger">{row.reasons.join(', ')}</Typography.Text>
      : <Typography.Text type="secondary">{row.note ?? '-'}</Typography.Text>) },
    { title: 'ความผิดปกติ', dataIndex: 'p_value', width: 110, align: 'right',
      render: (value: number | null) => (value == null ? '-' : (
        <Tooltip title="โอกาสที่ช่วงไม่ขายยาวขนาดนี้จะเกิดโดยบังเอิญ (ยิ่งน้อยยิ่งผิดปกติ)">
          {value < 0.001 ? '< 0.1%' : `${(value * 100).toFixed(1)}%`}
        </Tooltip>
      )),
      sorter: (a, b) => (a.p_value ?? 1) - (b.p_value ?? 1) },
  ]

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Text type="secondary">
        นับเฉพาะวันที่สาขามีบิล (รวมยอดขายและ stockonly ไม่รวมรายการย่อยของเซ็ต) · ติดป้าย ควรตรวจสอบ เมื่อช่วงที่ไม่ได้ขายยาวผิดปกติจนไม่น่าเกิดโดยบังเอิญ
        (ทดสอบทางสถิติ ควบคุมผลบวกลวง {data?.fdr_percent ?? 5}%) · สินค้าที่ขายน้อยกว่า {data?.min_tested_days ?? 5} วันจะไม่ทดสอบ
        {data && data.excluded_count > 0 && ` · ซ่อน ${data.excluded_count} รายการตามการตั้งค่า`}
        {' '}<SettingsHint to="/stock-continuity-exclusions">ตั้งค่ารายการที่ไม่แสดง</SettingsHint>
      </Typography.Text>
      {report.error && <ErrorAlert error={report.error} />}
      {data && data.missing_days.length > 0 && (
        <Alert type="warning" showIcon message={`ไม่มีข้อมูลการขายของสาขา ${data.missing_days.length} วัน`}
          description={data.missing_days.map(formatDate).join(', ')} />
      )}
      {data && (
        <Flex wrap gap="middle" align="center">
          <Select mode="multiple" allowClear placeholder="กลุ่มสินค้า (ทั้งหมด)" style={{ minWidth: 220 }} value={groups}
            onChange={changeGroups} maxTagCount="responsive" aria-label="กลุ่มสินค้า"
            options={groupOptions.map((value) => ({ value, label: value }))} />
          <Select mode="multiple" allowClear placeholder="หมวด (ทั้งหมด)" style={{ minWidth: 260 }} value={departments}
            onChange={setDepartments} maxTagCount="responsive" aria-label="หมวดสินค้า"
            options={departmentOptions.map((value) => ({ value, label: value }))} />
        </Flex>
      )}
      {data && (
        <Flex wrap gap="middle" align="center">
          <Segmented<Pattern | 'ALL' | 'FLAGGED'> value={filter} onChange={setFilter} options={[
            { value: 'ALL', label: `ทั้งหมด (${scoped.length})` },
            { value: 'FLAGGED', label: `ควรตรวจสอบ (${scoped.filter((row) => row.flagged).length})` },
            ...(Object.keys(patternText) as Pattern[]).map((key) => ({ value: key, label: `${patternText[key]} (${patternCounts[key] ?? 0})` })),
          ]} />
          <Space size={12} wrap>
            <Space size={4}><span style={{ display: 'inline-block', width: 14, height: 14, background: 'rgba(22, 119, 255, 0.8)' }} />ขาย (เข้ม = มาก)</Space>
            <Space size={4}><span style={{ display: 'inline-block', width: 14, height: 14, background: '#fff1f0', border: '1px solid #ffa39e' }} />ไม่ได้ขาย</Space>
            <Space size={4}><span style={{ display: 'inline-block', width: 14, height: 14, background: 'repeating-linear-gradient(45deg, #d9d9d9 0 2px, transparent 2px 4px)' }} />ไม่มีข้อมูล</Space>
          </Space>
        </Flex>
      )}
      <Table<ContinuityProduct> rowKey="product_code" size="small" bordered loading={report.isFetching} dataSource={rows}
        columns={columns} scroll={{ x: 1550 }} pagination={{ defaultPageSize: 50, showSizeChanger: true }}
        locale={{ emptyText: <Empty description={branchKey ? 'ไม่มีข้อมูล' : 'เลือกสาขา'} /> }} />
    </Space>
  )
}

export function BalanceTab({ year, month, branchKey, search, mode }: Props) {
  const [cause, setCause] = useState<Cause | 'ALL' | 'PROBLEM'>('PROBLEM')
  const [sources, setSources] = useState<string[]>([])
  const report = useQuery({
    queryKey: ['stock-report', 'balance', year, month, branchKey],
    queryFn: () => api.get<BalanceReport>(`${PATH}/balance?year=${year}&month=${month}&branch_key=${branchKey}`),
    enabled: !!branchKey,
  })
  const data = report.data
  const sourceCounts = useMemo(() => countBy(data?.rows ?? [], (row) => row.order_from), [data])
  const scoped = useMemo(() => {
    const text = search.trim().toLowerCase()
    return (data?.rows ?? []).filter((row) => (!sources.length || sources.includes(row.order_from))
      && matches(text, row.material_code, row.material_name))
  }, [data, sources, search])
  const rows = useMemo(() => scoped.filter((row) => cause === 'ALL'
    || (cause === 'PROBLEM' ? row.cause !== 'OK' : row.cause === cause)), [scoped, cause])
  const causeCounts = useMemo(() => countBy(scoped, (row) => row.cause), [scoped])

  const display = (row: BalanceRow) => mode === 'display' && !!row.display_factor
  const quantity = (row: BalanceRow, value: string) =>
    formatQuantity(display(row) ? String(Math.round((Number(value) / Number(row.display_factor)) * 100) / 100) : value)
  const amount = (key: 'opening' | 'received' | 'out' | 'used' | 'closing' | 'minimum', title: string, strong = false) => ({
    title, key, align: 'right' as const, width: 110,
    render: (_: unknown, row: BalanceRow) => (
      <Typography.Text strong={strong} type={Number(row[key]) < 0 ? 'danger' : undefined}>{quantity(row, row[key])}</Typography.Text>
    ),
  })
  const columns: ColumnsType<BalanceRow> = [
    { title: 'รหัส', dataIndex: 'material_code', fixed: 'left', width: 110 },
    { title: 'วัตถุดิบ', dataIndex: 'material_name', fixed: 'left', width: 200 },
    { title: 'Order From', dataIndex: 'order_from', width: 130, render: (value: string) => (
      <Tag color={orderFromColors[value]}>{orderFromLabels[value] ?? value}</Tag>
    ) },
    { title: 'หน่วย', key: 'unit', width: 90, render: (_, row) => (display(row) ? row.display_unit : row.base_unit) ?? '-' },
    { ...amount('opening', 'ยกยอดต้นเดือน'), render: (_: unknown, row: BalanceRow) => (row.opening_known
      ? quantity(row, row.opening) : <Tooltip title="ไม่อยู่ใน Template ของเดือนก่อน"><Tag>ไม่ทราบ</Tag></Tooltip>) },
    amount('received', 'รับเข้า (+)'),
    amount('out', 'โอนออก + Waste (−)'),
    amount('used', 'ใช้จากการขาย + stockonly (−)'),
    amount('closing', 'คงเหลือวันสุดท้าย', true),
    amount('minimum', 'ต่ำสุดระหว่างเดือน', true),
    { title: 'เริ่มติดลบ', dataIndex: 'first_negative', width: 100, render: (value: string | null) => (value ? formatDate(value) : '-') },
    { title: 'สาเหตุ', dataIndex: 'cause', width: 200, fixed: 'right', render: (value: Cause) => (
      <Tooltip title={causeTag[value].help}><Tag color={causeTag[value].color}>{causeTag[value].text}</Tag></Tooltip>
    ) },
    { title: 'หมายเหตุ', dataIndex: 'issues', width: 240,
      render: (issues: string[]) => issues.map((text) => <div key={text}><Typography.Text type="warning">{text}</Typography.Text></div>) },
  ]
  const dailyColumns = (row: BalanceRow): ColumnsType<BalanceDay> => [
    { title: 'วันที่', dataIndex: 'day', width: 110, render: formatDate },
    ...(['received', 'out', 'used', 'balance'] as const).map((key) => ({
      title: { received: 'รับเข้า', out: 'โอนออก + Waste', used: 'ใช้', balance: 'คงเหลือ' }[key],
      key, align: 'right' as const, width: 120,
      render: (_: unknown, day: BalanceDay) => (
        <Typography.Text type={key === 'balance' && Number(day.balance) < 0 ? 'danger' : undefined}>
          {Number(day[key]) === 0 && key !== 'balance' ? '' : quantity(row, day[key])}
        </Typography.Text>
      ),
    })),
  ]
  const problems = scoped.length - (causeCounts.OK ?? 0)

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Text type="secondary">
        เดินยอดรายวันของวัตถุดิบที่ถูกใช้จากการขาย: ยกยอดต้นเดือน + รับเข้า − โอนออก − Waste − ใช้จากการขายและ stockonly
        (รับเข้าของวันนั้นนับก่อนการใช้) · ยอมให้ติดลบไม่เกินหนึ่งหน่วยสั่ง
        {data?.last_day && ` · ข้อมูลถึง ${formatDate(data.last_day)}`}
        {' '}<SettingsHint to="/stock-display-units">ตั้งค่าหน่วยแสดงผล</SettingsHint>
      </Typography.Text>
      {report.error && <ErrorAlert error={report.error} />}
      {data && (
        <Select mode="multiple" allowClear placeholder="แหล่งสั่ง Order From (ทั้งหมด)" style={{ minWidth: 300, maxWidth: 600 }}
          value={sources} onChange={setSources} aria-label="แหล่งสั่ง Order From"
          options={Object.keys(sourceCounts).sort((a, b) => orderFromOrder.indexOf(a) - orderFromOrder.indexOf(b))
            .map((value) => ({ value, label: `${orderFromLabels[value] ?? value} (${sourceCounts[value]})` }))} />
      )}
      {data && (
        <Segmented<Cause | 'ALL' | 'PROBLEM'> value={cause} onChange={setCause} options={[
          { value: 'PROBLEM', label: `มีปัญหา (${problems})` },
          { value: 'ALL', label: `ทั้งหมด (${scoped.length})` },
          ...(Object.keys(causeTag) as Cause[]).map((key) => ({ value: key, label: `${causeTag[key].text} (${causeCounts[key] ?? 0})` })),
        ]} />
      )}
      <Table<BalanceRow> rowKey="material_code" size="small" bordered loading={report.isFetching} dataSource={rows}
        columns={columns} scroll={{ x: 1930 }} pagination={{ defaultPageSize: 50, showSizeChanger: true }}
        expandable={{
          rowExpandable: (row) => row.daily.length > 0,
          expandedRowRender: (row) => (
            <Table<BalanceDay> rowKey="day" size="small" dataSource={row.daily} columns={dailyColumns(row)}
              pagination={false} style={{ maxWidth: 640 }} />
          ),
        }}
        locale={{ emptyText: <Empty description={branchKey ? 'ไม่มีข้อมูล' : 'เลือกสาขา'} /> }} />
    </Space>
  )
}
