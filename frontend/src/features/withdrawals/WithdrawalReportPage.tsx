import { DownloadOutlined } from '@ant-design/icons'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Collapse, DatePicker, Empty, Flex, Popover, Radio, Segmented, Space, Statistic, Table, Tag, theme, Typography } from 'antd'
import thaiPickerLocale from 'antd/es/date-picker/locale/th_TH'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import buddhistEra from 'dayjs/plugin/buddhistEra'
import { useState, type ReactNode } from 'react'
import { api } from '../../api/client'
import { useWithdrawalScopes } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { ScopeToggle } from '../../components/ScopeToggle'
import { formatDate, formatMoney, formatQuantity } from '../../lib/format'

dayjs.extend(buddhistEra)

const buddhistPickerLocale = {
  ...thaiPickerLocale,
  lang: { ...thaiPickerLocale.lang, yearFormat: 'BBBB', cellYearFormat: 'BBBB', monthBeforeYear: true },
}

type WithdrawalScope = 'CENTRAL_KITCHEN' | 'BRANCH'
type WithdrawalPeriod = { year: number; month: number } | { start_date: string; end_date: string }
type PdfDimension = 'source' | 'cost_type'

interface WithdrawalDetail {
  date: string
  branch: string | null
  destination: string | null
  quantity: string
}

interface WithdrawalItem {
  material_code: string
  material_name: string | null
  material_unit: string | null
  quantity: string
  withdrawal_amount: string
  line_count: number
  details: WithdrawalDetail[]
}
interface CostTypeTotal {
  cost_type: string | null
  withdrawal_amount: string
  share_of_total: string | null
  share_of_sales: string | null
}
interface CostTypeGroup extends CostTypeTotal {
  share_of_source: string | null
  line_count: number
  items: WithdrawalItem[]
}
interface OrderFromGroup {
  orderfrom: string | null
  withdrawal_amount: string
  share_of_total: string | null
  share_of_sales: string | null
  line_count: number
  cost_types: CostTypeGroup[]
}
interface WithdrawalSummary {
  withdrawal_amount: string
  sales_net: string
  withdrawal_percent: string | null
  line_count: number
  item_count: number
  opening_amount?: string
  opening_percent?: string | null
  combined_percent?: string | null
  average_food_cost_percent?: string | null
  food_cost_diff_percent?: string | null
}
interface BranchSummary extends WithdrawalSummary {
  branch_key: string
  branch_name: string
  short_name: string
}
interface Shop {
  branch_key: string
  short_name: string
  branch: string | null
  branch_thai: string | null
}
interface WithdrawalResponse extends WithdrawalSummary {
  scope: WithdrawalScope
  start_date: string
  end_date: string
  shop?: string | null
  shops?: Shop[]
  opening_date?: string
  branches?: BranchSummary[]
  branch_total?: WithdrawalSummary
  groups: OrderFromGroup[]
  cost_type_totals: CostTypeTotal[]
}

const money = (value: string | null | undefined) => formatMoney(value)
const percent = (value: string | null) => value == null ? '-' : `${formatMoney(value)}%`
const sourceLabel = (value: string | null) => value ?? 'ไม่ระบุแหล่งที่มา'
const typeLabel = (value: string | null) => value ?? 'ไม่ระบุ CostType'

interface BarRow { label: string; value: string; share?: string | null; salesShare?: string | null; color: string }

const shareText = (row: BarRow) => {
  const parts = [
    row.share != null && percent(row.share),
    row.salesShare != null && `${percent(row.salesShare)} ของยอดขาย`,
  ].filter(Boolean)
  return parts.length ? ` (${parts.join(' · ')})` : ''
}

function AmountBars({ title, rows }: { title: string; rows: BarRow[] }) {
  const { token } = theme.useToken()
  if (!rows.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="ไม่มีรายการเบิก" />
  const values = rows.map((row) => Number(row.value))
  const min = Math.min(0, ...values)
  const max = Math.max(0, ...values)
  const range = max - min || 1
  const zero = -min / range * 100
  return (
    <Flex vertical gap={12} role="group" aria-label={title}>
      {rows.map((row, index) => {
        const width = Math.abs(values[index]) / range * 100
        return (
          <div key={index}>
            <Flex justify="space-between" gap={8} wrap>
              <span>{row.label}</span>
              <Typography.Text strong>
                {money(row.value)} บาท{shareText(row)}
              </Typography.Text>
            </Flex>
            <div aria-hidden="true" style={{ height: 10, position: 'relative', background: token.colorFillSecondary }}>
              <div style={{ position: 'absolute', top: 0, bottom: 0, left: `${values[index] < 0 ? zero - width : zero}%`,
                width: `${width}%`, background: row.color }} />
              {min < 0 && <div style={{ position: 'absolute', top: 0, bottom: 0, left: `${zero}%`,
                borderLeft: `1px solid ${token.colorTextSecondary}` }} />}
            </div>
          </div>
        )
      })}
    </Flex>
  )
}

const pieColors = ['#d65a32', '#2875b3', '#388458', '#8e56a9', '#b78118', '#007f82', '#ba477d', '#677484']

function AmountPie({ title, rows }: { title: string; rows: BarRow[] }) {
  const { token } = theme.useToken()
  if (!rows.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="ไม่มีรายการเบิก" />

  const values = rows.map((row) => Number(row.value))
  if (values.some((value) => value < 0)) {
    return (
      <>
        <Alert type="info" showIcon title="มียอดติดลบ จึงใช้กราฟแท่งแทนกราฟวงกลม" />
        <AmountBars title={title} rows={rows} />
      </>
    )
  }
  const total = values.reduce((sum, value) => sum + value, 0)
  if (!total) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="มูลค่าเบิกรวมเป็นศูนย์" />

  let cumulative = 0
  const stops: string[] = []
  for (const [index, row] of rows.entries()) {
    const value = values[index]
    if (!value) continue
    const start = cumulative / total * 100
    cumulative += value
    stops.push(`${row.color} ${start}% ${cumulative / total * 100}%`)
  }
  return (
    <Flex align="center" justify="center" wrap gap={16} role="group" aria-label={title}>
      <div aria-hidden="true" style={{
        width: 176, maxWidth: '100%', aspectRatio: '1 / 1', borderRadius: '50%',
        background: `conic-gradient(${stops.join(', ')})`,
      }} />
      <Flex vertical gap={6} style={{ flex: '1 1 200px', minWidth: 0 }}>
        {rows.map((row, index) => (
          <Flex key={index} align="center" gap={8}>
            <span aria-hidden="true" style={{ width: 10, height: 10, borderRadius: '50%', flexShrink: 0,
              background: row.color, border: `1px solid ${token.colorBorder}` }} />
            <Flex justify="space-between" gap={8} wrap style={{ flex: 1 }}>
              <span>{row.label}</span>
              <Typography.Text strong>
                {money(row.value)} บาท{shareText(row)}
              </Typography.Text>
            </Flex>
          </Flex>
        ))}
      </Flex>
    </Flex>
  )
}

function WithdrawalCharts({ data }: { data: WithdrawalResponse }) {
  const { token } = theme.useToken()
  const [dimension, setDimension] = useState<'source' | 'type'>('source')
  const rows = dimension === 'source'
    ? data.groups.map((group) => ({ label: sourceLabel(group.orderfrom), value: group.withdrawal_amount,
      share: group.share_of_total, salesShare: group.share_of_sales }))
    : data.cost_type_totals.map((group) => ({ label: typeLabel(group.cost_type), value: group.withdrawal_amount,
      share: group.share_of_total, salesShare: group.share_of_sales }))
  rows.sort((a, b) => Number(b.value) - Number(a.value))
  return (
    <Flex wrap gap={16} align="flex-start">
      <Card size="small" title="มูลค่าเบิกเทียบยอดขายสุทธิ" style={{ flex: '1 1 240px', maxWidth: 380, minWidth: 0 }}>
        <AmountBars title="มูลค่าเบิกเทียบยอดขายสุทธิ" rows={[
          { label: 'มูลค่าเบิก', value: data.withdrawal_amount, color: token.colorPrimary },
          { label: 'ยอดขายสุทธิ', value: data.sales_net, color: token.colorSuccess },
        ]} />
      </Card>
      <Card size="small" title="เปรียบเทียบมูลค่าเบิก" style={{ flex: '3 1 480px', minWidth: 0 }}>
        <Flex vertical gap={12}>
          <Segmented value={dimension} onChange={setDimension} options={[
            { value: 'source', label: 'ตามแหล่งสั่ง' },
            { value: 'type', label: 'ตาม CostType' },
          ]} />
          <AmountPie title={dimension === 'source' ? 'ยอดเบิกตามแหล่งสั่ง' : 'ยอดเบิกตาม CostType'}
            rows={rows.map((row, index) => ({ ...row, color: pieColors[index % pieColors.length] }))} />
        </Flex>
      </Card>
    </Flex>
  )
}

function Breakdown({ groups, scope, shop }: {
  groups: OrderFromGroup[]; scope: 'CENTRAL_KITCHEN' | 'BRANCH'; shop?: string
}) {
  if (!groups.length) return <Empty description="ไม่มีรายการเบิกในเดือนที่เลือก" />
  return (
    <Collapse items={groups.map((source) => ({
      key: source.orderfrom ?? 'UNRESOLVED',
      label: <Flex gap={12} wrap>
        <b>{sourceLabel(source.orderfrom)}</b>
        <Typography.Text type="secondary">
          {source.cost_types.reduce((sum, group) => sum + group.items.length, 0).toLocaleString()} รายการ
        </Typography.Text>
      </Flex>,
      extra: <Flex gap={4} wrap><b>{money(source.withdrawal_amount)} บาท</b>
        <Tag>{percent(source.share_of_total)} ของยอดเบิกรวม</Tag>
        <Tag color="green">{percent(source.share_of_sales)} ของยอดขาย</Tag></Flex>,
      children: source.cost_types.length ? (
        <Collapse size="small" items={source.cost_types.map((costType) => ({
          key: costType.cost_type ?? 'UNCLASSIFIED',
          label: <Flex gap={12} wrap>
            <span>{typeLabel(costType.cost_type)}</span>
            <Typography.Text type="secondary">{costType.items.length} วัตถุดิบ</Typography.Text>
          </Flex>,
          extra: <Flex gap={4} wrap><b>{money(costType.withdrawal_amount)} บาท</b>
            <Tag>{percent(costType.share_of_total)} ของยอดเบิกรวม</Tag>
            <Tag>{percent(costType.share_of_source)} ของ {sourceLabel(source.orderfrom)}</Tag>
            <Tag color="green">{percent(costType.share_of_sales)} ของยอดขาย</Tag></Flex>,
          children: (
            <Table<WithdrawalItem> size="small" rowKey={(row) => `${row.material_code}:${row.material_unit ?? ''}`}
              dataSource={costType.items} pagination={{ pageSize: 20, hideOnSinglePage: true }}
              scroll={{ x: 760 }} columns={[
                { title: 'รหัสวัตถุดิบ', dataIndex: 'material_code', width: 140 },
                { title: 'ชื่อวัตถุดิบ', dataIndex: 'material_name', render: (value: string | null) => value ?? '-' },
                { title: 'จำนวนเบิกรวม', align: 'right', width: 160, render: (_, row) => (
                  <Popover trigger={['hover', 'focus', 'click']} title="รายละเอียดจำนวนเบิก"
                    content={<div style={{ maxHeight: 300, maxWidth: 480, overflow: 'auto' }}>
                      <Table<WithdrawalDetail> size="small" pagination={false} dataSource={row.details}
                        rowKey={(_, index) => String(index)} columns={[
                          { title: 'วันที่', dataIndex: 'date', render: (value: string | null) =>
                            scope === 'BRANCH' && value ? dayjs(value).format('DD/MM/BBBB') : formatDate(value) },
                          ...(scope === 'CENTRAL_KITCHEN' ? [{
                            title: 'โอนไป', dataIndex: 'destination',
                            render: (value: string | null) => value ?? 'รับตรง',
                          }] : !shop ? [{ title: 'สาขา', dataIndex: 'branch' }] : []),
                          { title: 'จำนวน', dataIndex: 'quantity', align: 'right' as const,
                            render: (value: string) => `${formatQuantity(value)} ${row.material_unit ?? ''}` },
                        ]} />
                    </div>}>
                    <Button type="link" style={{ padding: 0 }} aria-label={`ดูรายละเอียด ${row.material_code}`}>
                      {formatQuantity(row.quantity)} {row.material_unit ?? ''}
                    </Button>
                  </Popover>) },
                { title: 'มูลค่าเบิก', dataIndex: 'withdrawal_amount', align: 'right', width: 140, render: money },
              ]} />
          ),
        }))} />
      ) : <Empty description="ไม่มีข้อมูล CostType" />,
    }))} />
  )
}

const withdrawalPath = '/api/v1/food-cost/withdrawals'

function useWithdrawalReport(scope: WithdrawalScope, period: WithdrawalPeriod, shop?: string) {
  return useQuery({
    queryKey: ['withdrawal-report', scope, period, shop],
    queryFn: () => api.get<WithdrawalResponse>(withdrawalPath, { scope, ...period, shop }),
  })
}

function PdfDownload({ data }: { data: WithdrawalResponse }) {
  const [dimension, setDimension] = useState<PdfDimension>('source')
  const download = useMutation({
    mutationFn: () => {
      const { scope, start_date, end_date } = data
      const query = new URLSearchParams({ scope, dimension })
      if (scope === 'BRANCH') {
        query.set('start_date', start_date)
        query.set('end_date', end_date)
      } else {
        const month = dayjs(start_date)
        query.set('year', String(month.year()))
        query.set('month', String(month.month() + 1))
      }
      const filename = `withdrawals-${scope.toLowerCase()}-${start_date}-${end_date}-${dimension}.pdf`
      return api.download(`${withdrawalPath}.pdf?${query}`, filename)
    },
  })

  return (
    <Space orientation="vertical" size={8}>
      <Space wrap>
        <Segmented<PdfDimension> aria-label="จัดกลุ่มรายงาน PDF" value={dimension} onChange={(value) => {
          download.reset()
          setDimension(value)
        }} disabled={download.isPending} options={[
          { value: 'source', label: 'ตามแหล่งสั่ง' },
          { value: 'cost_type', label: 'ตาม CostType' },
        ]} />
        <Button icon={<DownloadOutlined />} loading={download.isPending} onClick={() => download.mutate()}>
          ดาวน์โหลด PDF
        </Button>
      </Space>
      {data.scope === 'BRANCH' && <Typography.Text type="secondary">
        PDF แสดงยอดรวมทุกสาขาและแยกรายสาขา
      </Typography.Text>}
      <ErrorAlert error={download.error} />
    </Space>
  )
}

const tileColors = {
  opening: '#8e56a9', withdrawal: '#2875b3', sales: '#388458', items: '#677484',
  combined: '#d65a32', foodCost: '#007f82', diff: '#ba477d',
}

function StatTile({ title, value, suffix, color, emphasis }: {
  title: string; value: string | number; suffix?: string; color: string; emphasis?: boolean
}) {
  const { token } = theme.useToken()
  return (
    <div style={{
      padding: '10px 14px', borderRadius: token.borderRadiusLG, borderLeft: `4px solid ${color}`,
      background: `${color}${emphasis ? '24' : '12'}`,
      boxShadow: emphasis ? `inset 0 0 0 1px ${color}55` : undefined,
    }}>
      <Statistic title={title} value={value} suffix={suffix} styles={{
        title: { color: token.colorTextSecondary, fontSize: 13, marginBottom: 2 },
        content: { color, fontSize: 22, fontWeight: emphasis ? 700 : 600 },
        suffix: { fontSize: 13, color: token.colorTextSecondary },
      }} />
    </div>
  )
}

function TileRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Flex vertical gap={8}>
      <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 600, letterSpacing: 0.4 }}>
        {label}
      </Typography.Text>
      <div style={{ display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fill, minmax(170px, 1fr))' }}>
        {children}
      </div>
    </Flex>
  )
}

const signedPercent = (value: string | null | undefined) =>
  value != null && Number(value) > 0 ? `+${percent(value)}` : percent(value ?? null)

function ReportTotals({ data, foodCostTitle = 'Food Cost' }: { data: WithdrawalSummary; foodCostTitle?: string }) {
  const { token } = theme.useToken()
  return (
    <Flex vertical gap={16} style={{ padding: 16, borderRadius: token.borderRadiusLG,
      background: token.colorFillQuaternary, border: `1px solid ${token.colorBorderSecondary}` }}>
      <TileRow label="ยอดเงิน">
        {data.opening_amount != null &&
          <StatTile title="ยอดยกมา" value={money(data.opening_amount)} suffix="บาท" color={tileColors.opening} />}
        <StatTile title="มูลค่าเบิก" value={money(data.withdrawal_amount)} suffix="บาท" color={tileColors.withdrawal} />
        <StatTile title="ยอดขายสุทธิ" value={money(data.sales_net)} suffix="บาท" color={tileColors.sales} />
        <StatTile title="รายการ" value={data.item_count} color={tileColors.items} />
      </TileRow>
      <TileRow label="เทียบยอดขาย (%)">
        {data.opening_amount != null &&
          <StatTile title="ยอดยกมาเทียบยอดขาย" value={percent(data.opening_percent ?? null)} color={tileColors.opening} />}
        <StatTile title="เบิกเทียบยอดขาย" value={percent(data.withdrawal_percent)} color={tileColors.withdrawal} />
        {data.combined_percent !== undefined &&
          <StatTile title="ยอดรวม" value={percent(data.combined_percent)} color={tileColors.combined} emphasis />}
        {data.average_food_cost_percent !== undefined &&
          <StatTile title={foodCostTitle} value={percent(data.average_food_cost_percent)} color={tileColors.foodCost} />}
        {data.food_cost_diff_percent !== undefined &&
          <StatTile title="Safety Stock" value={signedPercent(data.food_cost_diff_percent)} color={tileColors.diff} emphasis />}
      </TileRow>
    </Flex>
  )
}

function CentralKitchenReport({ month }: { month: dayjs.Dayjs }) {
  const query = useWithdrawalReport('CENTRAL_KITCHEN', { year: month.year(), month: month.month() + 1 })
  return (
    <Card title="Central Kitchen" loading={query.isLoading && !query.data}>
      <ErrorAlert error={query.error} />
      {query.data && <Space orientation="vertical" size={20} style={{ width: '100%' }}>
        <ReportTotals data={query.data} />
        <PdfDownload data={query.data} />
        <Typography.Text type="secondary">
          มูลค่าเบิกจากเอกสารโอนย้ายสินค้าออกจาก Central Kitchen เทียบกับยอดขายสุทธิรวมทุกสาขา
        </Typography.Text>
        <WithdrawalCharts data={query.data} />
        <Breakdown groups={query.data.groups} scope="CENTRAL_KITCHEN" />
      </Space>}
    </Card>
  )
}

function BranchReport({ period }: { period: WithdrawalPeriod }) {
  const [shop, setShop] = useState<string>()
  const query = useWithdrawalReport('BRANCH', period, shop)
  const data = query.data
  const branches = data?.branches ?? []
  const columns: ColumnsType<BranchSummary> = [
    { title: 'สาขา', dataIndex: 'branch_name', render: (name: string, row) => (
      <Space size={4}>{name}<Tag>{row.short_name}</Tag></Space>) },
    { title: 'ยอดยกมา', dataIndex: 'opening_amount', align: 'right', render: money },
    { title: 'มูลค่าเบิก', dataIndex: 'withdrawal_amount', align: 'right', render: money },
    { title: 'ยอดขายสุทธิ', dataIndex: 'sales_net', align: 'right', render: money },
    { title: '% ยอดยกมาต่อยอดขาย', dataIndex: 'opening_percent', align: 'right',
      render: (value: string | null | undefined) => percent(value ?? null) },
    { title: '% เบิกต่อยอดขาย', dataIndex: 'withdrawal_percent', align: 'right', render: percent },
    { title: 'ยอดรวม', dataIndex: 'combined_percent', align: 'right',
      render: (value: string | null | undefined) => percent(value ?? null) },
    { title: 'Food Cost', dataIndex: 'average_food_cost_percent', align: 'right',
      render: (value: string | null | undefined) => percent(value ?? null) },
    { title: 'Safety Stock', dataIndex: 'food_cost_diff_percent', align: 'right',
      render: (value: string | null | undefined) => percent(value ?? null) },
    { title: 'รายการ', dataIndex: 'item_count', align: 'right' },
  ]
  // const openingNote = data?.opening_date
  //   ? `ยอดยกมา = มูลค่าใบยกยอดสินค้า ณ ${dayjs(data.opening_date).format('DD/MM/BBBB')} · ` : ''

  return (
    <Card title="Branch" loading={query.isLoading && !data}>
      <ErrorAlert error={query.error} />
      {data && <Space orientation="vertical" size={20} style={{ width: '100%' }}>
        <Space orientation="vertical" size={8}>
          <Typography.Text type="secondary">เลือกสาขาเพื่อดูรายละเอียด หรือเลือกทั้งหมดเพื่อดูยอดรวม</Typography.Text>
          <Radio.Group optionType="button" buttonStyle="solid" value={shop ?? 'ALL'} onChange={(event) => {
            setShop(event.target.value === 'ALL' ? undefined : event.target.value)
          }} options={[
            { value: 'ALL', label: 'ทั้งหมด' },
            ...branches.filter((branch) => !branch.branch_key.startsWith('unmapped:')).map((branch) => ({
              value: branch.branch_key, label: <span title={branch.branch_name}>{branch.short_name}</span>,
            })),
          ]} />
        </Space>
        <ReportTotals data={shop ? data : data.branch_total ?? data}
          foodCostTitle={shop ? 'Food Cost' : 'ต้นทุนเฉลี่ยรวม'} />
        {/* <Typography.Text type="secondary">
          {openingNote}Food Cost = Σ(ต้นทุนสูตรปัจจุบัน × จำนวนขายในช่วง) / Σ(ราคาทานที่ร้านไม่รวม VAT × จำนวนขาย) เพื่อใช้ฐานเดียวกับยอดขายสุทธิ
          {' · '}ยอดรวม = ยอดยกมาเทียบยอดขาย + เบิกเทียบยอดขาย · Diff = ยอดรวม − Food Cost
        </Typography.Text> */}
        <PdfDownload data={data} />
        <WithdrawalCharts data={data} />
        <Breakdown groups={data.groups} scope="BRANCH" shop={shop} />
        {!shop && <Table<BranchSummary> rowKey="branch_key" dataSource={branches} columns={columns}
          pagination={false} scroll={{ x: 1180 }} size="small"
          summary={() => {
            const total = data.branch_total
            return total ? (
              <Table.Summary.Row>
                <Table.Summary.Cell index={0}><b>รวมทุกสาขา</b></Table.Summary.Cell>
                <Table.Summary.Cell index={1} align="right"><b>{money(total.opening_amount)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={2} align="right"><b>{money(total.withdrawal_amount)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={3} align="right"><b>{money(total.sales_net)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={4} align="right"><b>{percent(total.opening_percent ?? null)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={5} align="right"><b>{percent(total.withdrawal_percent)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={6} align="right"><b>{percent(total.combined_percent ?? null)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={7} align="right">
                  <b title="ต้นทุนเฉลี่ยรวม">{percent(total.average_food_cost_percent ?? null)}</b>
                </Table.Summary.Cell>
                <Table.Summary.Cell index={8} align="right"><b>{percent(total.food_cost_diff_percent ?? null)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={9} align="right"><b>{total.item_count}</b></Table.Summary.Cell>
              </Table.Summary.Row>
            ) : null
          }} />}
      </Space>}
    </Card>
  )
}

export function WithdrawalReportPage() {
  const scopes = useWithdrawalScopes()
  const [month, setMonth] = useState(dayjs())
  const [range, setRange] = useState<[dayjs.Dayjs, dayjs.Dayjs]>(() => {
    const today = dayjs()
    return [today.startOf('month'), today.endOf('month')]
  })
  const [scope, setScope] = useState(scopes[0])

  return (
    <>
      <section className="page-heading"><div className="eyebrow">WITHDRAWAL REPORT</div>
        <h1>รายงานยอดเบิกวัตถุดิบ</h1>
        <p>แยกตามแหล่งสั่งและ CostType พร้อมเทียบมูลค่าเบิกกับยอดขายสุทธิในช่วงที่เลือก</p></section>
      {!scopes.length ? <Alert type="warning" showIcon title="บัญชีนี้ยังไม่ได้รับสิทธิ์ดูยอดเบิกของครัวกลางหรือสาขา" /> : (
        <Space orientation="vertical" size={16} style={{ width: '100%' }}>
          <Card>
            <Space wrap size={24}>
              <Space orientation="vertical" size={4}>
                <Typography.Text type="secondary">{scope === 'BRANCH' ? 'ช่วงวันที่ (พ.ศ.)' : 'เดือน'}</Typography.Text>
                {scope === 'BRANCH' ? (
                  <DatePicker.RangePicker locale={buddhistPickerLocale} format="DD/MM/BBBB" inputReadOnly
                    allowClear={false} value={range} onChange={(value) => {
                      if (value?.[0] && value[1]) setRange([value[0], value[1]])
                    }} />
                ) : (
                  <DatePicker picker="month" format="MM/YYYY" allowClear={false} value={month}
                    onChange={(value) => value && setMonth(value)} />
                )}
              </Space>
              {scopes.length > 1 && <ScopeToggle scopes={scopes} value={scope}
                onChange={(value) => setScope(value)} />}
            </Space>
            {/* <Typography.Paragraph type="secondary" style={{ marginTop: 12, marginBottom: 0 }}>
              มูลค่าเบิก = จำนวน × ราคาต่อหน่วยในเอกสาร · CostType ใช้ค่าปัจจุบันจาก MongoDB
              {' · '}ยอดขายสุทธิ = ยอดขาย − ส่วนลด (ไม่รวม Service Charge และ VAT) ใช้เป็นฐานของทุก % เทียบยอดขาย
            </Typography.Paragraph> */}
          </Card>
          {scope === 'CENTRAL_KITCHEN' ? <CentralKitchenReport month={month} /> : <BranchReport period={{
            start_date: range[0].format('YYYY-MM-DD'), end_date: range[1].format('YYYY-MM-DD'),
          }} />}
        </Space>
      )}
    </>
  )
}
