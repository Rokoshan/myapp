import { ApartmentOutlined, CalendarOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { Alert, Card, Col, DatePicker, Drawer, Empty, Row, Segmented, Space, Statistic, Table, Tag, Typography } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import { useState } from 'react'
import { Link } from 'react-router'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatMoney, formatQuantity, recipeTypeLabel } from '../../lib/format'
import type { RecipeType } from '../../api/types'

interface Usage {
  recipe_id: number; recipe_code: string; recipe_name: string; recipe_type: RecipeType; branch_key: string | null
  version_no: number; effective_from: string | null; output_quantity: string; output_unit_code: string
  output_material_code: string | null
  via: { recipe_id: number; recipe_code: string; recipe_name: string; material_code: string }[]
  used_material_code: string; used_material_name: string | null
  lines: { quantity: string; unit_code: string; yield_factor: string | null }[]
  base_quantity: string | null; base_unit: string | null; cost: string | null; issue: string | null
}
interface WhereUsed { code: string; name: string; base_unit: string | null; date: string; items: Usage[]; truncated: boolean }

export function WhereUsedDrawer({ material, onClose }: { material: { code: string; name: string } | null; onClose: () => void }) {
  const [date, setDate] = useState<Dayjs>(dayjs())
  const [scope, setScope] = useState<'all' | 'menu' | 'direct'>('all')
  const day = date.format('YYYY-MM-DD')
  const query = useQuery({
    queryKey: ['material-where-used', material?.code, day],
    enabled: material !== null,
    queryFn: () => api.get<WhereUsed>(`/api/v1/material-cost/where-used/${encodeURIComponent(material!.code)}?on=${day}`),
  })
  const items = query.data?.items ?? []
  const shown = items.filter((row) => scope === 'all' || (scope === 'menu' ? !row.output_material_code : !row.via.length))
  return (
    <Drawer open={material !== null} onClose={onClose} size="large" styles={{ wrapper: { width: 'min(1100px, 100vw)' } }}
      title={<Space orientation="vertical" size={0}><Typography.Text type="secondary" style={{ fontSize: 12 }}>WHERE USED</Typography.Text>
        <span>{material?.name} <Typography.Text type="secondary">{material?.code}</Typography.Text></span></Space>}
      extra={<Space><CalendarOutlined /><DatePicker aria-label="วันที่ของสูตร" value={date} allowClear={false} format="DD/MM/YYYY"
        onChange={(d) => d && setDate(d)} /></Space>}>
      <Row gutter={12} style={{ marginBottom: 16 }}>
        <Col span={8}><Card size="small"><Statistic title="ใช้โดยตรง" value={items.filter((r) => !r.via.length).length} suffix="สูตร" /></Card></Col>
        <Col span={8}><Card size="small"><Statistic title="ผ่านสูตรกึ่งสำเร็จ" value={items.filter((r) => r.via.length).length} suffix="สูตร" /></Card></Col>
        <Col span={8}><Card size="small"><Statistic title="เมนูที่ได้รับผล" value={new Set(items.filter((r) => !r.output_material_code).map((r) => r.recipe_id)).size} suffix="เมนู" /></Card></Col>
      </Row>
      <Space style={{ marginBottom: 12, justifyContent: 'space-between', width: '100%' }} wrap>
        <Segmented value={scope} onChange={setScope} options={[
          { value: 'all', label: 'ทั้งหมด' }, { value: 'direct', label: 'ใช้โดยตรง' }, { value: 'menu', label: 'เฉพาะเมนู' }]} />
        <Typography.Text type="secondary">สูตรเวอร์ชันที่มีผล ณ {formatDate(day)} · ปริมาณต่อ 1 รอบการผลิตของสูตร</Typography.Text>
      </Space>
      {query.data?.truncated && <Alert type="warning" showIcon title="แสดงเพียง 500 รายการแรก" style={{ marginBottom: 12 }} />}
      <ErrorAlert error={query.error} />
      <Table<Usage> size="middle" loading={query.isFetching} dataSource={shown} pagination={false} scroll={{ x: 900 }}
        rowKey={(row) => [...row.via.map((v) => v.recipe_id), row.recipe_id].join('>')}
        locale={{ emptyText: <Empty description="ยังไม่มีสูตรที่ใช้วัตถุดิบนี้ในวันที่เลือก" /> }}
        columns={[
          { title: 'สูตร', width: 240, render: (_, row) => <>
            <Link to={`/recipes/${row.recipe_id}`}>{row.recipe_name}</Link>
            <div><Typography.Text type="secondary">{row.recipe_code} · V{row.version_no}</Typography.Text></div>
            <Space size={4} style={{ marginTop: 4 }} wrap>
              <Tag color={row.output_material_code ? 'gold' : 'green'}>{row.output_material_code ? 'กึ่งสำเร็จ' : 'เมนู'}</Tag>
              <Tag>{recipeTypeLabel[row.recipe_type]}{row.branch_key ? ` ${row.branch_key}` : ''}</Tag>
            </Space></> },
          { title: 'เส้นทาง', width: 260, render: (_, row) => row.via.length
            ? <Space size={2} wrap><ApartmentOutlined />{row.via.map((step) =>
              <Tag key={step.recipe_id} color="orange">{step.recipe_name}</Tag>)}</Space>
            : <Tag color="blue">ใช้โดยตรง</Tag> },
          { title: 'ใส่ในสูตร', render: (_, row) => <>
            {row.lines.map((line, i) => <div key={i}>{formatQuantity(line.quantity)} {line.unit_code}
              {line.yield_factor && <Typography.Text type="secondary"> (yield {formatQuantity(line.yield_factor)})</Typography.Text>}</div>)}
            {row.via.length > 0 && <Typography.Text type="secondary">{row.used_material_name ?? row.used_material_code}</Typography.Text>}</> },
          { title: `คิดเป็น${query.data ? ` ${query.data.name}` : ''}`, align: 'right', render: (_, row) => row.base_quantity === null ? '-'
            : <><Typography.Text strong>{formatQuantity(row.base_quantity)}</Typography.Text> {row.base_unit}
              <div><Typography.Text type="secondary">ต่อ {formatQuantity(row.output_quantity)} {row.output_unit_code}</Typography.Text></div></> },
          { title: 'ต้นทุนส่วนนี้', align: 'right', render: (_, row) => <>
            {row.cost === null ? '-' : formatMoney(row.cost)}
            {row.issue && <div><Typography.Text type="warning">{row.issue}</Typography.Text></div>}</> },
          { title: 'มีผลตั้งแต่', dataIndex: 'effective_from', render: formatDate },
        ]} />
    </Drawer>
  )
}
