import { ApartmentOutlined, FilterOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Checkbox, Col, Input, InputNumber, Radio, Row, Select, Space, Table, Tag, Typography } from 'antd'
import dayjs from 'dayjs'
import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../../api/client'
import { usePermission } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatQuantity } from '../../lib/format'
import { WhereUsedDrawer } from './WhereUsedDrawer'

interface MaterialOption { code: string; name: string; baseUnit: string; active?: boolean }
interface PriceRow {
  id: string; code: string; name: string; base_unit: string | null; effective_date: string | null
  amount: string | null; quantity: string | null; unit: string | null
  unit_price: string | null; base_unit_price: string | null; source: string | null; issue: string | null
}
interface Report { items: PriceRow[]; total: number; year: number; month: number; end_year: number; end_month: number }
interface YearMonth { year: number; month: number }
interface Filter { start: YearMonth; end: YearMonth | null; codes: string[] | null }

const MAX_RANGE_MONTHS = 60
const months = Array.from({ length: 12 }, (_, i) => ({ value: i + 1, label: dayjs().locale('th').month(i).format('MMMM') }))
const monthIndex = (value: YearMonth) => value.year * 12 + value.month - 1
const periodLabel = (value: YearMonth) => `${months[value.month - 1].label} ${value.year}`

function MonthYearInput({ label, value, onChange }: { label: string; value: YearMonth; onChange: (value: YearMonth) => void }) {
  return (
    <Space wrap>
      <Select aria-label={`เดือน${label}`} value={value.month} options={months} onChange={(month) => onChange({ ...value, month })} style={{ width: 140 }} />
      <InputNumber aria-label={`ปี ค.ศ.${label}`} value={value.year} min={1} max={9998} precision={0} style={{ width: 100 }}
        onChange={(year) => year !== null && onChange({ ...value, year })} />
    </Space>
  )
}

// Ant Design only scrolls horizontally at the bottom of .ant-table-body; mirror it with a bar above the frozen header.
function useTopScrollbar(deps: unknown[]) {
  const wrap = useRef<HTMLDivElement>(null)
  const top = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    const body = wrap.current?.querySelector<HTMLDivElement>('.ant-table-body')
    const bar = top.current
    if (!body || !bar) return
    const measure = () => setWidth(body.scrollWidth > body.clientWidth ? body.scrollWidth - body.clientWidth + bar.clientWidth : 0)
    const fromBar = () => { if (body.scrollLeft !== bar.scrollLeft) body.scrollLeft = bar.scrollLeft }
    const fromBody = () => { if (bar.scrollLeft !== body.scrollLeft) bar.scrollLeft = body.scrollLeft }
    const observer = new ResizeObserver(measure)
    observer.observe(body)
    if (body.firstElementChild) observer.observe(body.firstElementChild)
    bar.addEventListener('scroll', fromBar)
    body.addEventListener('scroll', fromBody)
    measure()
    return () => { observer.disconnect(); bar.removeEventListener('scroll', fromBar); body.removeEventListener('scroll', fromBody) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
  return { wrap, top, width }
}

export function MaterialCostPage() {
  const now = { year: dayjs().year(), month: dayjs().month() + 1 }
  const [mode, setMode] = useState<'month' | 'range'>('month')
  const [start, setStart] = useState<YearMonth>(now)
  const [end, setEnd] = useState<YearMonth>(now)
  const [all, setAll] = useState(true)
  const [selected, setSelected] = useState<string[]>([])
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<Filter>({ start: now, end: null, codes: null })
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [usage, setUsage] = useState<{ code: string; name: string } | null>(null)
  const canViewRecipes = usePermission('recipes.view')
  const options = useQuery({ queryKey: ['material-options'], queryFn: () => api.get<MaterialOption[]>('/api/v1/material-cost/ingredients') })
  const report = useQuery({
    queryKey: ['material-report', filter, page, pageSize],
    queryFn: () => api.post<Report>('/api/v1/material-cost/report', {
      ...filter.start, ...(filter.end && { end_year: filter.end.year, end_month: filter.end.month }),
      codes: filter.codes, page, page_size: pageSize,
    }),
  })
  const visible = useMemo(() => (options.data ?? []).filter((item) =>
    `${item.code} ${item.name}`.toLocaleLowerCase().includes(search.toLocaleLowerCase())), [options.data, search])
  const rows = report.data?.items
  const pageCodes = useMemo(() => [...new Set((rows ?? []).map((row) => row.code))].sort(), [rows])
  const inUse = useQuery({
    queryKey: ['material-in-use', pageCodes],
    enabled: canViewRecipes && pageCodes.length > 0,
    queryFn: () => api.post<{ used: string[] }>('/api/v1/material-cost/where-used', { codes: pageCodes }),
    select: (data) => new Set(data.used),
  })
  // Rows arrive sorted by ingredient then oldest price first; merge the ingredient cell of consecutive rows.
  const spans = useMemo(() => (rows ?? []).map((row, i, list) => {
    if (i > 0 && list[i - 1].code === row.code) return 0
    let n = 1
    while (list[i + n]?.code === row.code) n++
    return n
  }), [rows])
  const { wrap, top, width } = useTopScrollbar([rows, report.isFetching])
  const rangeMonths = monthIndex(end) - monthIndex(start) + 1
  const rangeError = mode === 'range' && (rangeMonths < 1 ? 'เดือนสิ้นสุดต้องไม่อยู่ก่อนเดือนเริ่มต้น'
    : rangeMonths > MAX_RANGE_MONTHS ? `เลือกช่วงได้ไม่เกิน ${MAX_RANGE_MONTHS} เดือน` : '')
  const title = filter.end ? `${periodLabel(filter.start)} – ${periodLabel(filter.end)}` : periodLabel(filter.start)
  return (
    <>
      <section className="page-heading"><div className="eyebrow">COST EXPLORER</div><h1>Material Cost</h1>
        <p>ประวัติราคาวัตถุดิบต่อหน่วย · เลือกช่วงเวลาและรายการที่ต้องการดู</p></section>
      <Row gutter={[20, 20]}>
        <Col xs={24} lg={7}>
          <Card title={<Space><FilterOutlined />ตัวกรองรายงาน</Space>}>
            <Space orientation="vertical" size={18} style={{ width: '100%' }}>
              <div><Typography.Text strong>ช่วงเวลา (ค.ศ.)</Typography.Text>
                <Radio.Group value={mode} onChange={(e) => setMode(e.target.value)} optionType="button" buttonStyle="solid"
                  style={{ display: 'flex', margin: '8px 0 12px' }} options={[
                    { value: 'month', label: 'เดือน / ปี', style: { flex: 1, textAlign: 'center' } },
                    { value: 'range', label: 'ช่วงเวลา', style: { flex: 1, textAlign: 'center' } },
                  ]} />
                {mode === 'month'
                  ? <MonthYearInput label="" value={start} onChange={setStart} />
                  : <div className="material-period">
                    <div className="material-period-row"><span>เริ่ม</span><MonthYearInput label="เริ่มต้น" value={start} onChange={setStart} /></div>
                    <div className="material-period-row"><span>ถึง</span><MonthYearInput label="สิ้นสุด" value={end} onChange={setEnd} /></div>
                    {rangeError && <Typography.Text type="danger">{rangeError}</Typography.Text>}
                  </div>}
              </div>
              <Checkbox checked={all} onChange={(e) => setAll(e.target.checked)}>แสดงวัตถุดิบทั้งหมด</Checkbox>
              {!all && <>
                <Input.Search aria-label="ค้นหาวัตถุดิบ" placeholder="ค้นหารหัสหรือชื่อวัตถุดิบ" allowClear value={search} onChange={(e) => setSearch(e.target.value)} />
                <Space wrap>
                  <Button size="small" onClick={() => setSelected([...new Set([...selected, ...visible.map((v) => v.code)])])}>เลือกผลค้นหาทั้งหมด</Button>
                  <Button size="small" onClick={() => setSelected([])}>ล้างที่เลือก</Button>
                  <Tag>{selected.length} รายการ</Tag>
                </Space>
                <div className="material-checkboxes">
                  {visible.map((item) => <Checkbox key={item.code} checked={selected.includes(item.code)} onChange={(e) =>
                    setSelected(e.target.checked ? [...selected, item.code] : selected.filter((code) => code !== item.code))}>
                    <span>{item.name}</span><small>{item.code}{item.active === false ? ' · ปิดใช้งาน' : ''}</small>
                  </Checkbox>)}
                  {options.isPending && <Typography.Text>กำลังโหลดวัตถุดิบ...</Typography.Text>}
                  {!options.isPending && !visible.length && <Typography.Text type="secondary">ไม่พบวัตถุดิบ</Typography.Text>}
                </div>
              </>}
              <ErrorAlert error={options.error} />
              <Button type="primary" block size="large" disabled={(!all && selected.length === 0) || !!rangeError} onClick={() => {
                setFilter({ start, end: mode === 'range' ? end : null, codes: all ? null : [...selected] })
                setPage(1)
              }}>แสดงรายงาน</Button>
            </Space>
          </Card>
        </Col>
        <Col xs={24} lg={17}>
          <Card title={`ประวัติราคา · ${title}`}
            extra={<Tag color="volcano">{filter.codes === null ? 'วัตถุดิบทั้งหมด' : `${filter.codes.length} วัตถุดิบ`}</Tag>}>
            <Alert type="info" showIcon title="ราคาแต่ละรายการที่เริ่มมีผลในช่วงที่เลือก (ไม่รวม VAT)"
              description="แสดงทุกการเปลี่ยนราคาเรียงจากเก่าไปใหม่ ไม่ใช่ยอดซื้อหรือยอดเบิกรวม วัตถุดิบที่ไม่มีการเปลี่ยนราคาจะแสดงว่าไม่มีประวัติในช่วงนี้ ไม่ถือว่าราคาเป็นศูนย์" style={{ marginBottom: 20 }} />
            <ErrorAlert error={report.error} />
            <div className="material-table-wrap" ref={wrap}>
              <div className="table-top-scroll" ref={top} aria-hidden="true" style={{ visibility: width ? 'visible' : 'hidden' }}>
                <div style={{ width }} />
              </div>
              <Table<PriceRow> className="material-table" loading={report.isFetching} dataSource={rows}
                rowKey="id" rowClassName={(_, i) => (spans[i ?? 0] ? 'group-first' : '')}
                scroll={{ x: 1000, y: '62vh' }} pagination={{
                  current: page, pageSize, total: report.data?.total, showSizeChanger: true,
                  showTotal: (total) => `${total} แถวประวัติราคา`,
                  onChange: (p, size) => { setPage(size === pageSize ? p : 1); setPageSize(size) },
                }} columns={[
                  { title: 'วัตถุดิบ', fixed: 'left', width: 210, onCell: (_, i) => ({ rowSpan: spans[i ?? 0] }),
                    render: (_, row) => <>
                      <div>{canViewRecipes
                        ? <Typography.Link onClick={() => setUsage({ code: row.code, name: row.name })}>{row.name}</Typography.Link>
                        : row.name}</div>
                      <Typography.Text type="secondary">{row.code}</Typography.Text>
                      {canViewRecipes && <div><Button size="small" type="text" icon={<ApartmentOutlined />}
                        className={`where-used-button${inUse.data?.has(row.code) ? ' in-use' : ''}`}
                        title={inUse.data?.has(row.code) ? 'มีสูตรที่ใช้วัตถุดิบนี้อยู่' : 'ยังไม่มีสูตรที่ใช้วัตถุดิบนี้'}
                        onClick={() => setUsage({ code: row.code, name: row.name })}>ใช้ในสูตร</Button></div>}</> },
                  { title: 'วันที่มีผล', dataIndex: 'effective_date', render: formatDate },
                  { title: 'ราคา (บาท)', dataIndex: 'amount', align: 'right', render: (v: string | null) => formatQuantity(v) },
                  { title: 'ต่อจำนวน / หน่วย', render: (_, row) => row.quantity === null ? '-' : `${formatQuantity(row.quantity)} ${row.unit}` },
                  { title: 'บาท / หน่วยราคา', dataIndex: 'unit_price', align: 'right', render: (v: string | null) => formatQuantity(v) },
                  { title: 'บาท / หน่วยฐาน', align: 'right', render: (_, row) => row.base_unit_price === null ? '-' : `${formatQuantity(row.base_unit_price)} / ${row.base_unit}` },
                  { title: 'แหล่งราคา', dataIndex: 'source', render: (value: string | null) => value ?? '-' },
                  { title: 'หมายเหตุ', dataIndex: 'issue', render: (value: string | null) => value ? <Typography.Text type="warning">{value}</Typography.Text> : '-' },
                ]} />
            </div>
          </Card>
        </Col>
      </Row>
      <WhereUsedDrawer material={usage} onClose={() => setUsage(null)} />
    </>
  )
}
