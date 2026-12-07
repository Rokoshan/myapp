import { FilterOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Checkbox, Col, Input, InputNumber, Row, Select, Space, Table, Tag, Typography } from 'antd'
import dayjs from 'dayjs'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatQuantity } from '../../lib/format'

interface MaterialOption { code: string; name: string; baseUnit: string; active?: boolean }
interface PriceRow {
  id: string; code: string; name: string; base_unit: string | null; effective_date: string | null
  amount: string | null; quantity: string | null; unit: string | null
  unit_price: string | null; base_unit_price: string | null; source: string | null; issue: string | null
}
interface Report { items: PriceRow[]; total: number; year: number; month: number }

const months = Array.from({ length: 12 }, (_, i) => ({ value: i + 1, label: dayjs().locale('th').month(i).format('MMMM') }))

export function MaterialCostPage() {
  const [year, setYear] = useState(dayjs().year())
  const [month, setMonth] = useState(dayjs().month() + 1)
  const [all, setAll] = useState(true)
  const [selected, setSelected] = useState<string[]>([])
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<{ year: number; month: number; codes: string[] | null }>({ year, month, codes: null })
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const options = useQuery({ queryKey: ['material-options'], queryFn: () => api.get<MaterialOption[]>('/api/v1/material-cost/ingredients') })
  const report = useQuery({
    queryKey: ['material-report', filter, page, pageSize],
    queryFn: () => api.post<Report>('/api/v1/material-cost/report', { ...filter, page, page_size: pageSize }),
  })
  const visible = useMemo(() => (options.data ?? []).filter((item) =>
    `${item.code} ${item.name}`.toLocaleLowerCase().includes(search.toLocaleLowerCase())), [options.data, search])
  return (
    <>
      <section className="page-heading"><div className="eyebrow">COST EXPLORER</div><h1>Material Cost</h1>
        <p>ประวัติราคาวัตถุดิบต่อหน่วย · เลือกช่วงเวลาและรายการที่ต้องการดู</p></section>
      <Row gutter={[20, 20]}>
        <Col xs={24} lg={7}>
          <Card title={<Space><FilterOutlined />ตัวกรองรายงาน</Space>}>
            <Space orientation="vertical" size={18} style={{ width: '100%' }}>
              <div><Typography.Text strong>เดือน / ปี (ค.ศ.)</Typography.Text>
                <Space style={{ marginTop: 8 }} wrap>
                  <Select aria-label="เดือน" value={month} options={months} onChange={setMonth} style={{ width: 155 }} />
                  <InputNumber aria-label="ปี ค.ศ." value={year} min={1} max={9998} precision={0} onChange={(v) => v !== null && setYear(v)} />
                </Space></div>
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
              <Button type="primary" block size="large" disabled={!all && selected.length === 0} onClick={() => {
                setFilter({ year, month, codes: all ? null : [...selected] })
                setPage(1)
              }}>แสดงรายงาน</Button>
            </Space>
          </Card>
        </Col>
        <Col xs={24} lg={17}>
          <Card title={`ประวัติราคา · ${months[filter.month - 1].label} ${filter.year}`}
            extra={<Tag color="volcano">{filter.codes === null ? 'วัตถุดิบทั้งหมด' : `${filter.codes.length} วัตถุดิบ`}</Tag>}>
            <Alert type="info" showIcon title="ราคาแต่ละรายการที่เริ่มมีผลในเดือนที่เลือก (ไม่รวม VAT)"
              description="แสดงทุกการเปลี่ยนราคาในเดือนนี้ ไม่ใช่ยอดซื้อหรือยอดเบิกรวม วัตถุดิบที่ไม่มีการเปลี่ยนราคาจะแสดงว่าไม่มีประวัติในเดือนนี้ ไม่ถือว่าราคาเป็นศูนย์" style={{ marginBottom: 20 }} />
            <ErrorAlert error={report.error} />
            <Table<PriceRow> loading={report.isFetching} dataSource={report.data?.items}
              rowKey="id"
              scroll={{ x: 1000 }} pagination={{
                current: page, pageSize, total: report.data?.total, showSizeChanger: true,
                showTotal: (total) => `${total} แถวประวัติราคา`,
                onChange: (p, size) => { setPage(size === pageSize ? p : 1); setPageSize(size) },
              }} columns={[
                { title: 'วัตถุดิบ', fixed: 'left', width: 210, render: (_, row) => <><div>{row.name}</div><Typography.Text type="secondary">{row.code}</Typography.Text></> },
                { title: 'วันที่มีผล', dataIndex: 'effective_date', render: formatDate },
                { title: 'ราคา (บาท)', dataIndex: 'amount', align: 'right', render: (v: string | null) => formatQuantity(v) },
                { title: 'ต่อจำนวน / หน่วย', render: (_, row) => row.quantity === null ? '-' : `${formatQuantity(row.quantity)} ${row.unit}` },
                { title: 'บาท / หน่วยราคา', dataIndex: 'unit_price', align: 'right', render: (v: string | null) => formatQuantity(v) },
                { title: 'บาท / หน่วยฐาน', align: 'right', render: (_, row) => row.base_unit_price === null ? '-' : `${formatQuantity(row.base_unit_price)} / ${row.base_unit}` },
                { title: 'แหล่งราคา', dataIndex: 'source', render: (value: string | null) => value ?? '-' },
                { title: 'หมายเหตุ', dataIndex: 'issue', render: (value: string | null) => value ? <Typography.Text type="warning">{value}</Typography.Text> : '-' },
              ]} />
          </Card>
        </Col>
      </Row>
    </>
  )
}
