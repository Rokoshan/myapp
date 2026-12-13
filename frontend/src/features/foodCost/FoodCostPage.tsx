import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Alert, Badge, Button, Card, Collapse, DatePicker, Empty, Flex, Input, Radio, Skeleton, Space, Statistic, Table, Tag, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { api } from '../../api/client'
import type { RecipeType } from '../../api/types'
import { usePermission, useRecipeScopes } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { ScopeToggle } from '../../components/ScopeToggle'
import { formatDate, formatDateTime, formatMoney, formatQuantity } from '../../lib/format'
import { ExclusionsModal } from './ExclusionsModal'

interface RecipeCost {
  recipe_id: number
  recipe_code: string
  recipe_name: string | null
  branch_key: string | null
  version_no: number | null
  effective_from: string | null
  draft_version_id: number | null
  updated_at: string
  cost_date: string | null
  total_cost: string | null
  unit_cost: string | null
  output_quantity: string | null
  output_unit_code: string | null
}
interface DocumentUnit { unit: string; unit_code: string | null; unit_cost: string | null; rows: number; last_date: string }
interface KitchenItem extends RecipeCost { output_material_code: string; document_units: DocumentUnit[] }
interface KitchenResponse { cost_date: string; items: KitchenItem[] }

interface MenuItem extends Partial<RecipeCost> {
  product_code: string
  product_name: string | null
  group_name: string
  department_name: string
  price_eat_in: string | null
  sold_quantity: string | null
  sold_amount: string | null
  food_cost_percent?: string | null
  sold_cost?: string | null
  is_set?: boolean
  cost_source?: 'actual' | 'standard' | null
  standard_cost?: string | null
  actual_cost?: string | null
  missing_components?: string[]
  actual_missing_components?: string[]
  has_components?: boolean
  extra_price?: string | null
  effective_price?: string | null
  components_sold?: { product_code: string; product_name: string | null; quantity: string }[]
}
interface AverageCost {
  average_food_cost_percent: string | null
  average_item_count: number
  sold_cost: string
  sold_amount: string
}
interface Department extends AverageCost { department_name: string; items: MenuItem[] }
interface Group extends AverageCost { group_name: string; item_count: number; departments: Department[] }
interface Month { year: number; month: number }
interface Shop { branch_key: string; short_name: string; branch: string | null; branch_thai: string | null }
interface BranchResponse extends AverageCost {
  year: number
  month: number
  cost_date: string
  snapshot: Month | null
  months: Month[]
  shops: Shop[]
  shop: string | null
  groups: Group[]
  recipe_count: number
  material_recipes: KitchenItem[]
  without_recipe: Group[]
  without_recipe_count: number
  branch_materials: MenuItem[]
}
type UnrecipedView = 'products' | 'materials'
type GroupSummary = Omit<Group, 'departments'> & { departments: Omit<Department, 'items'>[] }
interface BranchCompare extends AverageCost {
  branch_key: string
  short_name: string
  branch_name: string
  groups: GroupSummary[]
}
interface CompareResponse { year: number; month: number; cost_date: string; total: AverageCost; branches: BranchCompare[] }
interface Totals { sold_amount: number; sold_cost: number }

const num = (value: string | null | undefined) => Number(value ?? 0)
const byNumber = (key: keyof MenuItem) => (a: MenuItem, b: MenuItem) => num(a[key] as string) - num(b[key] as string)
const share = (value: string | null | undefined, total: number) =>
  value == null || !total ? '-' : `${((num(value) / total) * 100).toFixed(1)}%`

function monthQuery(month: dayjs.Dayjs | null) {
  return month ? { year: month.year(), month: month.month() + 1 } : {}
}

function useBranchCost(month: dayjs.Dayjs | null, shop?: string) {
  return useQuery({
    queryKey: ['food-cost', 'branch', month?.format('YYYY-MM'), shop],
    queryFn: () => api.get<BranchResponse>('/api/v1/food-cost/branch', { ...monthQuery(month), shop }),
    placeholderData: keepPreviousData,
  })
}

function versionText(row: Partial<RecipeCost>) {
  return row.version_no ? `V${row.version_no} (${formatDate(row.effective_from)})` : '-'
}

function percentTag(value: string | null | undefined) {
  if (value == null) return <Typography.Text type="secondary">-</Typography.Text>
  const percent = Number(value)
  return <Tag color={percent > 35 ? 'red' : percent > 30 ? 'orange' : 'green'}>{formatMoney(value)}%</Tag>
}

function RecipeCodeLink({ row }: { row: { recipe_id?: number; recipe_code?: string; product_code?: string; is_set?: boolean } }) {
  const canView = usePermission('recipes.view')
  const code = row.recipe_code ?? row.product_code
  if (row.is_set) return <Link to="/set-menus">{code}</Link>
  return canView && row.recipe_id ? <Link to={`/recipes/${row.recipe_id}`}>{code}</Link> : <>{code}</>
}

function RecipeCostTable({ items, loading, unit = 'สูตร' }: { items: KitchenItem[]; loading: boolean; unit?: string }) {
  return (
    <Table<KitchenItem> rowKey="recipe_id" loading={loading} dataSource={items} scroll={{ x: 1100 }}
      pagination={{ pageSize: 50, showTotal: (total) => `ทั้งหมด ${total} ${unit}` }}
      columns={[
        { title: 'รหัสสูตร', dataIndex: 'recipe_code', render: (_, row) => <RecipeCodeLink row={row} /> },
        { title: 'ชื่อสูตร', dataIndex: 'recipe_name', render: (name: string | null, row) => (
          <Space orientation="vertical" size={0}>
            <Space size={4}>{name ?? '-'}{row.branch_key && <Tag>สาขา {row.branch_key}</Tag>}</Space>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>ผลิต {row.output_material_code}</Typography.Text>
          </Space>) },
        { title: 'เวอร์ชันปัจจุบัน', render: (_, row) => (
          <Space size={4}>{versionText(row)}{row.draft_version_id && <Tag color="gold">มีร่าง</Tag>}</Space>) },
        { title: 'แก้ไขล่าสุด', dataIndex: 'updated_at', render: formatDateTime },
        { title: 'ต้นทุนต่อสูตร', align: 'right', render: (_, row) => row.total_cost == null ? '-' : (
          <Space orientation="vertical" size={0} style={{ alignItems: 'flex-end' }}>
            <b>{formatMoney(row.total_cost)}</b>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              ได้ {formatQuantity(row.output_quantity)} {row.output_unit_code}
            </Typography.Text>
          </Space>) },
        { title: 'ต้นทุน / หน่วยผลิต', align: 'right', render: (_, row) => row.unit_cost == null ? '-'
          : `${formatMoney(row.unit_cost)} / ${row.output_unit_code}` },
        { title: 'ต้นทุนตามหน่วยใน document_transactions', render: (_, row) => row.document_units.length
          ? <Space orientation="vertical" size={2}>{row.document_units.map((unit) => (
            <span key={unit.unit} title={`${unit.rows} รายการ · ล่าสุด ${formatDate(unit.last_date)}`}>
              {unit.unit_cost == null ? <Typography.Text type="secondary">- / {unit.unit} (ไม่พบหน่วย)</Typography.Text>
                : <>{formatMoney(unit.unit_cost)} / {unit.unit}</>}
            </span>))}</Space>
          : <Typography.Text type="secondary">ยังไม่มีในเอกสาร</Typography.Text> },
      ]} />
  )
}

function CentralKitchenCost() {
  const [search, setSearch] = useState('')
  const query = useQuery({
    queryKey: ['food-cost', 'central-kitchen'],
    queryFn: () => api.get<KitchenResponse>('/api/v1/food-cost/central-kitchen'),
  })
  const items = useMemo(() => {
    const q = search.trim().toLowerCase()
    return (query.data?.items ?? []).filter((item) => !q
      || [item.recipe_code, item.recipe_name, item.output_material_code].some((v) => v?.toLowerCase().includes(q)))
  }, [query.data, search])

  return (
    <Card title={`ต้นทุนสูตรครัวกลาง · ณ ${formatDate(query.data?.cost_date)}`} extra={
      <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อสูตร / วัตถุดิบ" style={{ width: 280 }}
        value={search} onChange={(e) => setSearch(e.target.value)} />}>
      <ErrorAlert error={query.error} />
      <RecipeCostTable items={items} loading={query.isFetching} />
    </Card>
  )
}

const menuColumns = (totals: Totals): ColumnsType<MenuItem> => [
  { title: 'รหัสสินค้า / สูตร', dataIndex: 'product_code', width: 130, render: (_, row) => <RecipeCodeLink row={row} />,
    sorter: (a, b) => a.product_code.localeCompare(b.product_code) },
  { title: 'ชื่อเมนู', dataIndex: 'product_name', render: (name: string | null, row) => (
    <Space size={4}>{row.is_set && <Tag color="purple">Set</Tag>}{name ?? row.recipe_name ?? '-'}
      {row.branch_key && <Tag>สาขา {row.branch_key}</Tag>}</Space>),
    sorter: (a, b) => (a.product_name ?? '').localeCompare(b.product_name ?? '', 'th') },
  { title: 'เวอร์ชัน', width: 150, render: (_, row) => !row.is_set ? versionText(row)
    : row.cost_source === 'actual'
      ? <Tooltip title={`ต้นทุนมาตรฐาน ${formatMoney(row.standard_cost)}`}><Tag color="blue">ต้นทุนจริงจากบิล</Tag></Tooltip>
      : row.cost_source === 'standard' ? <Tag>ต้นทุนมาตรฐาน</Tag> : '-' },
  { title: 'ต้นทุน / หน่วย', align: 'right', width: 140, sorter: byNumber('unit_cost'), render: (_, row) => {
    if (row.unit_cost != null) return `${formatMoney(row.unit_cost)} / ${row.output_unit_code}`
    const missing = [...new Set([...(row.missing_components ?? []), ...(row.actual_missing_components ?? [])])]
    return row.is_set && missing.length
      ? <Tooltip title={`ส่วนประกอบที่ยังไม่มีต้นทุนสูตร: ${missing.join(', ')}`}>
        <Tag color="orange">ขาดต้นทุน {missing.length} รายการ</Tag></Tooltip>
      : <Tag color="orange">ยังไม่คิดต้นทุน</Tag>
  } },
  { title: 'ราคาขาย (ทานที่ร้าน)', dataIndex: 'price_eat_in', align: 'right', width: 150, sorter: byNumber('price_eat_in'), render: (price, row) =>
    row.is_set && Number(row.extra_price) ? (
      <Tooltip title={`ราคา Set ${formatMoney(price)} + ${row.cost_source === 'actual'
        ? 'ที่ลูกค้าจ่ายเพิ่มเฉลี่ยต่อ Set (รายการ ** ในบิล)' : 'ตัวเลือกที่มีราคาทุกครั้ง'} ${formatMoney(row.extra_price)}`}>
        <Space orientation="vertical" size={0} style={{ alignItems: 'flex-end' }}>
          <b>{formatMoney(row.effective_price)}</b>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {formatMoney(price)} + {formatMoney(row.extra_price)}
          </Typography.Text>
        </Space>
      </Tooltip>) : formatMoney(price) },
  { title: 'Food Cost %', dataIndex: 'food_cost_percent', align: 'center', width: 120, render: percentTag,
    sorter: byNumber('food_cost_percent') },
  { title: 'ขายในเดือน (จำนวน)', dataIndex: 'sold_quantity', align: 'right', width: 140, render: formatQuantity,
    sorter: byNumber('sold_quantity') },
  { title: 'ยอดขาย', dataIndex: 'sold_amount', align: 'right', width: 130, render: formatMoney,
    sorter: byNumber('sold_amount') },
  { title: <Tooltip title="สัดส่วนยอดขายของเมนูนี้ เทียบยอดขายรวมของหมวด">% ยอดขาย</Tooltip>, key: 'sales_share',
    align: 'right', width: 100, sorter: byNumber('sold_amount'), render: (_, row) => share(row.sold_amount, totals.sold_amount) },
  { title: 'ต้นทุนตามยอดขาย', dataIndex: 'sold_cost', align: 'right', width: 150, render: formatMoney,
    sorter: byNumber('sold_cost') },
  { title: <Tooltip title="สัดส่วนต้นทุนตามยอดขายของเมนูนี้ เทียบต้นทุนรวมของหมวด">% ต้นทุน</Tooltip>, key: 'cost_share',
    align: 'right', width: 100, sorter: byNumber('sold_cost'), render: (_, row) => share(row.sold_cost, totals.sold_cost) },
]

const unrecipedColumns = (totals: Totals): ColumnsType<MenuItem> => [
  { title: 'รหัสสินค้า', dataIndex: 'product_code', width: 130, sorter: (a, b) => a.product_code.localeCompare(b.product_code) },
  { title: 'ชื่อเมนู', dataIndex: 'product_name', render: (name: string | null, row) => (
    <Space size={4}>{name ?? '-'}{row.has_components && <Link to="/set-menus"><Tag color="purple">Set ยังไม่กำหนด</Tag></Link>}</Space>),
    sorter: (a, b) => (a.product_name ?? '').localeCompare(b.product_name ?? '', 'th') },
  { title: 'ราคาขาย (ทานที่ร้าน)', dataIndex: 'price_eat_in', align: 'right', width: 150, render: formatMoney,
    sorter: byNumber('price_eat_in') },
  { title: 'จำนวนที่ขาย', dataIndex: 'sold_quantity', align: 'right', width: 130, render: formatQuantity,
    sorter: byNumber('sold_quantity') },
  { title: 'ยอดขาย', dataIndex: 'sold_amount', align: 'right', width: 140, render: formatMoney, sorter: byNumber('sold_amount') },
  { title: '% ยอดขาย', key: 'sales_share', align: 'right', width: 100, sorter: byNumber('sold_amount'),
    render: (_, row) => share(row.sold_amount, totals.sold_amount) },
]

const totalsOf = (items: MenuItem[]): Totals => ({
  sold_amount: items.reduce((sum, item) => sum + num(item.sold_amount), 0),
  sold_cost: items.reduce((sum, item) => sum + num(item.sold_cost), 0),
})

// Set menus expand into the ** components sold on the month's bills (e.g. which dishes "อิ่มคุ้ม 1" sold).
const componentsExpandable = {
  rowExpandable: (row: MenuItem) => !!row.components_sold?.length,
  expandedRowRender: (row: MenuItem) => (
    <Space orientation="vertical" size={4} style={{ paddingLeft: 24 }}>
      <Typography.Text type="secondary">ส่วนประกอบที่ขายใน Set นี้ (จากรายการ ** ในบิล)</Typography.Text>
      <Table size="small" rowKey="product_code" pagination={false} style={{ maxWidth: 560 }}
        dataSource={row.components_sold}
        columns={[
          { title: 'รหัส', dataIndex: 'product_code', width: 120 },
          { title: 'รายการ', dataIndex: 'product_name', render: (name: string | null) => name ?? '-' },
          { title: 'จำนวน', dataIndex: 'quantity', align: 'right', width: 100, render: formatQuantity },
        ]} />
    </Space>
  ),
}

function AverageLabel({ cost }: { cost: AverageCost }) {
  return (
    <Space size={4} title={`เฉลี่ยถ่วงน้ำหนักตามยอดขายจาก ${cost.average_item_count} เมนูที่มีต้นทุน ราคา และยอดขาย`}>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>ต้นทุนเฉลี่ย</Typography.Text>
      {percentTag(cost.average_food_cost_percent)}
    </Space>
  )
}

function GroupCollapse({ groups, columns, showAverage = false, onExclude }: {
  groups: Group[]; columns: (totals: Totals) => ColumnsType<MenuItem>; showAverage?: boolean
  onExclude?: (item: MenuItem) => void
}) {
  return (
    <Collapse items={groups.map((group) => ({
      key: group.group_name,
      label: <Space><b>{group.group_name}</b><Badge count={group.item_count} color="#8a8178" overflowCount={9999} /></Space>,
      extra: showAverage ? <AverageLabel cost={group} /> : undefined,
      children: (
        <Collapse size="small" items={group.departments.map((department) => ({
          key: department.department_name,
          label: <Space>{department.department_name}<Badge count={department.items.length} color="#bfb5aa" overflowCount={9999} /></Space>,
          extra: showAverage ? <AverageLabel cost={department} /> : undefined,
          children: (
            <Table<MenuItem> size="small" rowKey="product_code" dataSource={department.items}
              columns={[...columns(totalsOf(department.items)), ...(onExclude ? [{
                title: 'จัดการ', key: 'exclude', width: 160,
                render: (_: unknown, row: MenuItem) => (
                  <Button size="small" onClick={() => onExclude(row)}>ยกเว้นจาก Food Cost</Button>
                ),
              }] : [])]} expandable={componentsExpandable}
              pagination={false} scroll={{ x: 1100 }} />
          ),
        }))} />
      ),
    }))} />
  )
}

interface CompareRow extends AverageCost { key: string; name: string; item_count?: number; children?: CompareRow[] }

const compareColumns: ColumnsType<CompareRow> = [
  { title: 'หมวด', dataIndex: 'name' },
  { title: 'เมนูที่ใช้คำนวณ', dataIndex: 'average_item_count', align: 'right', width: 130 },
  { title: 'ยอดขาย (เมนูที่มีต้นทุน)', dataIndex: 'sold_amount', align: 'right', width: 180, render: formatMoney },
  { title: 'ต้นทุนตามยอดขาย', dataIndex: 'sold_cost', align: 'right', width: 160, render: formatMoney },
  { title: 'ต้นทุนเฉลี่ย', dataIndex: 'average_food_cost_percent', align: 'center', width: 120, render: percentTag },
]

function BranchCompareCollapse({ month }: { month: dayjs.Dayjs | null }) {
  const [open, setOpen] = useState(false)
  const query = useQuery({
    queryKey: ['food-cost', 'branch-compare', month?.format('YYYY-MM')],
    queryFn: () => api.get<CompareResponse>('/api/v1/food-cost/branch-compare', monthQuery(month)),
    enabled: open,
  })
  const data = query.data

  return (
    <Collapse activeKey={open ? ['compare'] : []} onChange={(keys) => setOpen(keys.length > 0)} items={[{
      key: 'compare',
      label: <b>เปรียบเทียบต้นทุนทุกสาขา</b>,
      extra: data ? <AverageLabel cost={data.total} /> : undefined,
      children: query.isLoading ? <Skeleton active /> : (
        <>
          <ErrorAlert error={query.error} />
          {data && (
            <Table<BranchCompare> size="small" rowKey="branch_key" dataSource={data.branches} pagination={false}
              scroll={{ x: 800 }}
              expandable={{
                rowExpandable: (row) => row.groups.length > 0,
                expandedRowRender: (row) => (
                  <Table<CompareRow> size="small" pagination={false} columns={compareColumns}
                    dataSource={row.groups.map((group) => ({
                      ...group, key: group.group_name, name: group.group_name,
                      children: group.departments.map((department) => ({
                        ...department, key: `${group.group_name}/${department.department_name}`, name: department.department_name,
                      })),
                    }))} />
                ),
              }}
              columns={[
                { title: 'สาขา', dataIndex: 'branch_name', sorter: (a, b) => a.branch_name.localeCompare(b.branch_name, 'th'),
                  render: (name: string, row) => <Space size={4}>{name}<Tag>{row.short_name}</Tag></Space> },
                { title: 'ยอดขาย (เมนูที่มีต้นทุน)', dataIndex: 'sold_amount', align: 'right', width: 180, render: formatMoney,
                  sorter: (a, b) => num(a.sold_amount) - num(b.sold_amount) },
                { title: 'ต้นทุนตามยอดขาย', dataIndex: 'sold_cost', align: 'right', width: 160, render: formatMoney,
                  sorter: (a, b) => num(a.sold_cost) - num(b.sold_cost) },
                { title: 'ต้นทุนเฉลี่ย', dataIndex: 'average_food_cost_percent', align: 'center', width: 120, render: percentTag,
                  sorter: (a, b) => num(a.average_food_cost_percent) - num(b.average_food_cost_percent) },
              ]}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} />
                  <Table.Summary.Cell index={1}><b>รวมทุกสาขา</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={2} align="right"><b>{formatMoney(data.total.sold_amount)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={3} align="right"><b>{formatMoney(data.total.sold_cost)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={4} align="center">{percentTag(data.total.average_food_cost_percent)}</Table.Summary.Cell>
                </Table.Summary.Row>
              )} />
          )}
        </>
      ),
    }]} />
  )
}

function BranchCost() {
  const canEdit = usePermission('recipes.edit')
  const [exclusion, setExclusion] = useState<{ product_code?: string; product_name?: string | null } | null>(null)
  const exclude = canEdit ? (item: MenuItem) => setExclusion({
    product_code: item.product_code, product_name: item.product_name ?? item.recipe_name,
  }) : undefined
  const [month, setMonth] = useState<dayjs.Dayjs | null>(null)
  const [menuView, setMenuView] = useState<UnrecipedView>('products')
  const [shop, setShop] = useState<string>()
  const [unrecipedView, setUnrecipedView] = useState<UnrecipedView>('products')
  const query = useBranchCost(month)
  // Same cache entry as the main query when "ทั้งหมด" is selected.
  const menuQuery = useBranchCost(month, shop)
  const data = query.data
  const menus = menuQuery.data
  const selectedShop = data?.shops.find((s) => s.branch_key === shop)
  const shown = month ?? (data ? dayjs(new Date(data.year, data.month - 1, 1)) : null)
  const snapshot = data?.snapshot
  const snapshotDiffers = snapshot && data && (snapshot.year !== data.year || snapshot.month !== data.month)

  return (
    <Space orientation="vertical" size={16} style={{ width: '100%' }}>
      <Card loading={query.isLoading && !data}>
        <Space wrap size={32} align="center">
          <Space orientation="vertical" size={4}>
            <Typography.Text type="secondary">เดือนรายการสินค้า / ยอดขาย</Typography.Text>
            <DatePicker picker="month" format="MM/YYYY" allowClear={false} value={shown}
              onChange={(value) => setMonth(value)} />
          </Space>
          <Statistic title="เมนูที่มีสูตร" value={data?.recipe_count ?? 0} />
          <Statistic title="เมนูที่ขายแต่ยังไม่มีสูตร" value={data?.without_recipe_count ?? 0} />
          <Statistic title="ต้นทุนเฉลี่ยทั้งหมด" value={data?.average_food_cost_percent ?? '-'}
            suffix={data?.average_food_cost_percent == null ? undefined : '%'} />
          <Typography.Text type="secondary">
            ต้นทุน ณ {formatDate(data?.cost_date)} · Food Cost % = ต้นทุน / ราคาทานที่ร้าน (Set รวมเงินที่ลูกค้าจ่ายเพิ่ม)
            <br />ต้นทุนเฉลี่ย = Σ(ต้นทุน × จำนวนขาย) / Σ(ราคาทานที่ร้าน × จำนวนขาย)
          </Typography.Text>
        </Space>
        {snapshotDiffers && <Alert type="info" showIcon style={{ marginTop: 12 }}
          title={`ไม่มีรายการสินค้าของเดือนที่เลือก ใช้รายการสินค้าเดือน ${snapshot.month}/${snapshot.year} แทน`} />}
        {data && !snapshot && <Alert type="warning" showIcon style={{ marginTop: 12 }}
          title="ยังไม่มีข้อมูล product_monthly_snapshots" />}
      </Card>
      <ErrorAlert error={query.error} />
      <Flex justify="flex-end">
        <Button onClick={() => setExclusion({})}>จัดการรายการยกเว้น Food Cost</Button>
      </Flex>
      {exclusion && <ExclusionsModal initialValues={exclusion} canEdit={canEdit} onClose={() => setExclusion(null)} />}
      <Card title="เมนูที่มีสูตร (แยกตามหมวดหมู่)" loading={query.isLoading && !data} extra={
        <Space wrap>
        <Link to="/set-menus">จัดการ Set Menu</Link>
        <Radio.Group optionType="button" buttonStyle="solid" value={menuView}
          onChange={(e) => setMenuView(e.target.value)}
          options={[
            { value: 'products', label: `สินค้าขาย (${data?.recipe_count ?? 0})` },
            { value: 'materials', label: `วัตถุดิบสาขา (${data?.material_recipes.length ?? 0})` },
          ]} />
        </Space>}>
        {menuView === 'products' ? (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <BranchCompareCollapse month={month} />
            <Radio.Group optionType="button" value={shop ?? 'ALL'}
              onChange={(e) => setShop(e.target.value === 'ALL' ? undefined : e.target.value)}
              options={[{ value: 'ALL', label: 'ทั้งหมด' }, ...(data?.shops ?? []).map((s) => ({
                value: s.branch_key, label: <span title={s.branch_thai ?? s.branch ?? ''}>{s.short_name}</span> }))]} />
            {menuQuery.isFetching ? <Skeleton active /> : <ErrorAlert error={menuQuery.error} />}
            {!menuQuery.isFetching && (menus?.groups.length ? (
              <>
                <GroupCollapse groups={menus.groups} columns={menuColumns} showAverage onExclude={exclude} />
                <Flex justify="flex-end" align="center" gap={8} wrap style={{ paddingRight: 16 }}>
                  <b>ต้นทุนเฉลี่ยรวมทุกหมวด{selectedShop ? ` · สาขา ${selectedShop.short_name}` : ''}</b>
                  {percentTag(menus.average_food_cost_percent)}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    (จาก {menus.average_item_count} เมนูที่มียอดขาย)
                  </Typography.Text>
                  <Typography.Text>
                    ต้นทุนตามยอดขาย <b>{formatMoney(menus.sold_cost)}</b> / ยอดขาย <b>{formatMoney(menus.sold_amount)}</b>
                  </Typography.Text>
                </Flex>
              </>
            ) : <Empty description="ยังไม่มีเมนูที่มีสูตรสาขา (รหัสสูตร = รหัสสินค้า)" />)}
          </Space>
        ) : (
          <>
            <Typography.Paragraph type="secondary">
              สูตรสาขาที่รหัสขึ้นต้นด้วย BH และไม่อยู่ในรายการสินค้า = วัตถุดิบที่ผลิตจากครัวกลาง
            </Typography.Paragraph>
            <RecipeCostTable items={data?.material_recipes ?? []} loading={query.isFetching} unit="วัตถุดิบ" />
          </>
        )}
      </Card>
      <Card title="รายการที่ขายในเดือนนี้แต่ยังไม่มีสูตร" loading={query.isFetching} extra={
        <Radio.Group optionType="button" buttonStyle="solid" value={unrecipedView}
          onChange={(e) => setUnrecipedView(e.target.value)}
          options={[
            { value: 'products', label: `สินค้าขาย (${data?.without_recipe_count ?? 0})` },
            { value: 'materials', label: `วัตถุดิบสาขา (${data?.branch_materials.length ?? 0})` },
          ]} />}>
        {unrecipedView === 'products' ? (
          data?.without_recipe.length ? <GroupCollapse groups={data.without_recipe} columns={unrecipedColumns} onExclude={exclude} />
            : <Empty description="ทุกเมนูที่ขายมีสูตรแล้ว" />
        ) : (
          <>
            <Typography.Paragraph type="secondary">
              รหัสขึ้นต้นด้วย BH ที่ไม่อยู่ในรายการสินค้า = วัตถุดิบที่ผลิตจากครัวกลาง
            </Typography.Paragraph>
            <Table<MenuItem> size="small" rowKey="product_code" dataSource={data?.branch_materials ?? []}
              columns={unrecipedColumns(totalsOf(data?.branch_materials ?? []))
                .filter((column) => !('dataIndex' in column) || column.dataIndex !== 'price_eat_in')}
              pagination={{ pageSize: 50, hideOnSinglePage: true }} scroll={{ x: 700 }}
              locale={{ emptyText: <Empty description="ไม่มีวัตถุดิบสาขาที่ยังไม่มีสูตร" /> }} />
          </>
        )}
      </Card>
    </Space>
  )
}

export function FoodCostPage() {
  const scopes = useRecipeScopes()
  const [params, setParams] = useSearchParams()
  const requested = params.get('type') as RecipeType | null
  const scope = requested && scopes.includes(requested) ? requested : scopes[0]

  return (
    <>
      <section className="page-heading"><div className="eyebrow">FOOD COST</div><h1>ต้นทุนอาหาร</h1>
        <p>ต้นทุนสูตรครัวกลาง และ Food Cost % ของเมนูสาขาตามสูตรที่ใช้งานอยู่</p></section>
      {!scope ? <Alert type="warning" showIcon title="บัญชีนี้ยังไม่ได้รับสิทธิ์ข้อมูลครัวกลางหรือสาขา" /> : (
        <Space orientation="vertical" size={16} style={{ width: '100%' }}>
          <ScopeToggle scopes={scopes} value={scope} onChange={(value) => setParams({ type: value }, { replace: true })} />
          {scope === 'CENTRAL_KITCHEN' ? <CentralKitchenCost /> : <BranchCost />}
        </Space>
      )}
    </>
  )
}
