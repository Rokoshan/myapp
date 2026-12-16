import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Collapse, DatePicker, Empty, Flex, Popover, Radio, Segmented, Space, Statistic, Table, Tag, theme, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import { useState } from 'react'
import { api } from '../../api/client'
import { useRecipeScopes } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { ScopeToggle } from '../../components/ScopeToggle'
import { formatDate, formatMoney, formatQuantity } from '../../lib/format'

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
  line_count: number
  cost_types: CostTypeGroup[]
}
interface WithdrawalSummary {
  withdrawal_amount: string
  sales_net: string
  withdrawal_percent: string | null
  line_count: number
  item_count: number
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
  scope: 'CENTRAL_KITCHEN' | 'BRANCH'
  year: number
  month: number
  shop?: string | null
  shops?: Shop[]
  branches?: BranchSummary[]
  branch_total?: WithdrawalSummary
  groups: OrderFromGroup[]
  cost_type_totals: CostTypeTotal[]
}

const money = (value: string | null | undefined) => formatMoney(value)
const percent = (value: string | null) => value == null ? '-' : `${formatMoney(value)}%`
const sourceLabel = (value: string | null) => value ?? 'ไม่ระบุแหล่งที่มา'
const typeLabel = (value: string | null) => value ?? 'ไม่ระบุ CostType'

interface BarRow { label: string; value: string; share?: string | null; color: string }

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
                {money(row.value)} บาท{row.share != null && ` (${percent(row.share)})`}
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
                {money(row.value)} บาท{row.share != null && ` (${percent(row.share)})`}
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
      share: group.share_of_total }))
    : data.cost_type_totals.map((group) => ({ label: typeLabel(group.cost_type), value: group.withdrawal_amount,
      share: group.share_of_total }))
  rows.sort((a, b) => Number(b.value) - Number(a.value))
  return (
    <Flex wrap gap={16}>
      <Card size="small" title="มูลค่าเบิกเทียบยอดขายสุทธิ" style={{ flex: '1 1 320px', minWidth: 0 }}>
        <AmountBars title="มูลค่าเบิกเทียบยอดขายสุทธิ" rows={[
          { label: 'มูลค่าเบิก', value: data.withdrawal_amount, color: token.colorPrimary },
          { label: 'ยอดขายสุทธิ', value: data.sales_net, color: token.colorSuccess },
        ]} />
      </Card>
      <Card size="small" title="เปรียบเทียบมูลค่าเบิก" style={{ flex: '1 1 360px', minWidth: 0 }}>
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
        <Tag>{percent(source.share_of_total)} ของยอดเบิกรวม</Tag></Flex>,
      children: source.cost_types.length ? (
        <Collapse size="small" items={source.cost_types.map((costType) => ({
          key: costType.cost_type ?? 'UNCLASSIFIED',
          label: <Flex gap={12} wrap>
            <span>{typeLabel(costType.cost_type)}</span>
            <Typography.Text type="secondary">{costType.items.length} วัตถุดิบ</Typography.Text>
          </Flex>,
          extra: <Flex gap={4} wrap><b>{money(costType.withdrawal_amount)} บาท</b>
            <Tag>{percent(costType.share_of_total)} ของยอดเบิกรวม</Tag>
            <Tag>{percent(costType.share_of_source)} ของ {sourceLabel(source.orderfrom)}</Tag></Flex>,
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
                          { title: 'วันที่', dataIndex: 'date', render: formatDate },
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

function useWithdrawalReport(scope: 'CENTRAL_KITCHEN' | 'BRANCH', month: dayjs.Dayjs, shop?: string) {
  return useQuery({
    queryKey: ['withdrawal-report', scope, month.format('YYYY-MM'), shop],
    queryFn: () => api.get<WithdrawalResponse>('/api/v1/food-cost/withdrawals', {
      scope, year: month.year(), month: month.month() + 1, shop,
    }),
  })
}

function ReportTotals({ data }: { data: WithdrawalSummary }) {
  return (
    <Space wrap size={28}>
      <Statistic title="มูลค่าเบิก" value={money(data.withdrawal_amount)} suffix="บาท" />
      <Statistic title="ยอดขายสุทธิ" value={money(data.sales_net)} suffix="บาท" />
      <Statistic title="เบิกเทียบยอดขาย" value={percent(data.withdrawal_percent)} />
      <Statistic title="รายการ" value={data.item_count} />
    </Space>
  )
}

function CentralKitchenReport({ month }: { month: dayjs.Dayjs }) {
  const query = useWithdrawalReport('CENTRAL_KITCHEN', month)
  return (
    <Card title="Central Kitchen" loading={query.isLoading && !query.data}>
      <ErrorAlert error={query.error} />
      {query.data && <Space orientation="vertical" size={20} style={{ width: '100%' }}>
        <ReportTotals data={query.data} />
        <Typography.Text type="secondary">
          มูลค่าเบิกจากเอกสารตามกติกา ending_template เทียบกับยอดขายสุทธิรวมทุกสาขา
        </Typography.Text>
        <WithdrawalCharts data={query.data} />
        <Breakdown groups={query.data.groups} scope="CENTRAL_KITCHEN" />
      </Space>}
    </Card>
  )
}

function BranchReport({ month }: { month: dayjs.Dayjs }) {
  const [shop, setShop] = useState<string>()
  const query = useWithdrawalReport('BRANCH', month, shop)
  const data = query.data
  const branches = data?.branches ?? []
  const columns: ColumnsType<BranchSummary> = [
    { title: 'สาขา', dataIndex: 'branch_name', render: (name: string, row) => (
      <Space size={4}>{name}<Tag>{row.short_name}</Tag></Space>) },
    { title: 'มูลค่าเบิก', dataIndex: 'withdrawal_amount', align: 'right', render: money },
    { title: 'ยอดขายสุทธิ', dataIndex: 'sales_net', align: 'right', render: money },
    { title: '% เบิกต่อยอดขาย', dataIndex: 'withdrawal_percent', align: 'right', render: percent },
    { title: 'รายการ', dataIndex: 'item_count', align: 'right' },
  ]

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
        <ReportTotals data={shop ? data : data.branch_total ?? data} />
        <WithdrawalCharts data={data} />
        <Breakdown groups={data.groups} scope="BRANCH" shop={shop} />
        {!shop && <Table<BranchSummary> rowKey="branch_key" dataSource={branches} columns={columns}
          pagination={false} scroll={{ x: 720 }} size="small"
          summary={() => {
            const total = data.branch_total
            return total ? (
              <Table.Summary.Row>
                <Table.Summary.Cell index={0}><b>รวมทุกสาขา</b></Table.Summary.Cell>
                <Table.Summary.Cell index={1} align="right"><b>{money(total.withdrawal_amount)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={2} align="right"><b>{money(total.sales_net)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={3} align="right"><b>{percent(total.withdrawal_percent)}</b></Table.Summary.Cell>
                <Table.Summary.Cell index={4} align="right"><b>{total.item_count}</b></Table.Summary.Cell>
              </Table.Summary.Row>
            ) : null
          }} />}
      </Space>}
    </Card>
  )
}

export function WithdrawalReportPage() {
  const scopes = useRecipeScopes()
  const [month, setMonth] = useState(dayjs())
  const [scope, setScope] = useState(scopes[0])

  return (
    <>
      <section className="page-heading"><div className="eyebrow">WITHDRAWAL REPORT</div>
        <h1>รายงานยอดเบิกวัตถุดิบ</h1>
        <p>แยกตามแหล่งที่มาและ CostType พร้อมเทียบมูลค่าเบิกกับยอดขายสุทธิรายเดือน</p></section>
      {!scopes.length ? <Alert type="warning" showIcon title="บัญชีนี้ยังไม่ได้รับสิทธิ์ข้อมูลครัวกลางหรือสาขา" /> : (
        <Space orientation="vertical" size={16} style={{ width: '100%' }}>
          <Card>
            <Space wrap size={24}>
              <Space orientation="vertical" size={4}>
                <Typography.Text type="secondary">เดือน</Typography.Text>
                <DatePicker picker="month" format="MM/YYYY" allowClear={false} value={month}
                  onChange={(value) => value && setMonth(value)} />
              </Space>
              {scopes.length > 1 && <ScopeToggle scopes={scopes} value={scope}
                onChange={(value) => setScope(value)} />}
            </Space>
            <Typography.Paragraph type="secondary" style={{ marginTop: 12, marginBottom: 0 }}>
              มูลค่าเบิก = จำนวน × ราคาต่อหน่วยในเอกสาร · CostType ใช้ค่าปัจจุบันจาก MongoDB
            </Typography.Paragraph>
          </Card>
          {scope === 'CENTRAL_KITCHEN' ? <CentralKitchenReport month={month} /> : <BranchReport month={month} />}
        </Space>
      )}
    </>
  )
}
