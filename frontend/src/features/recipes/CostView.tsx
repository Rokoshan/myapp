import { Alert, Descriptions, Table, Tag, Typography } from 'antd'
import type { CostLine, CostResult } from '../../api/types'
import { formatDate, formatMoney, formatQuantity } from '../../lib/format'

const num = (v: string | null | undefined) => Number(v ?? 0)

export function CostView({ cost }: { cost: CostResult }) {
  const linesTotal = cost.lines.reduce((sum, line) => sum + num(line.line_cost), 0)
  return (
    <>
      {!cost.is_complete && (
        <Alert
          type="warning"
          showIcon
          title="ต้นทุนไม่ครบ: มีวัตถุดิบที่ไม่พบราคา ณ วันที่คำนวณ"
          style={{ marginBottom: 16 }}
        />
      )}
      <Descriptions size="small" bordered column={{ xs: 1, sm: 2, lg: 4 }} style={{ marginBottom: 16 }}>
        <Descriptions.Item label="เวอร์ชัน">V{cost.version_no}</Descriptions.Item>
        <Descriptions.Item label="วันที่คิดต้นทุน">{formatDate(cost.cost_date)}</Descriptions.Item>
        <Descriptions.Item label="สาขา">{cost.cost_branch_key ?? 'มาตรฐาน'}</Descriptions.Item>
        <Descriptions.Item label="ผลผลิต">
          {formatQuantity(cost.output_quantity)} {cost.output_unit_code}
        </Descriptions.Item>
        <Descriptions.Item label="ค่าวัตถุดิบ">{formatMoney(cost.material_cost)}</Descriptions.Item>
        <Descriptions.Item label="ค่าใช้จ่ายอื่น">{formatMoney(cost.additional_cost)}</Descriptions.Item>
        <Descriptions.Item label="ต้นทุนรวม">
          <Typography.Text strong>{formatMoney(cost.total_cost)}</Typography.Text>
        </Descriptions.Item>
        <Descriptions.Item label={`ต้นทุน / ${cost.output_unit_code}`}>
          <Typography.Text strong type="success">
            {formatMoney(cost.unit_cost)}
          </Typography.Text>
        </Descriptions.Item>
      </Descriptions>
      <Table<CostLine>
        rowKey="line_no"
        size="small"
        pagination={false}
        dataSource={cost.lines}
        scroll={{ x: 900 }}
        columns={[
          { title: '#', dataIndex: 'line_no', width: 60, sorter: (a, b) => a.line_no - b.line_no, defaultSortOrder: 'ascend' },
          {
            title: 'วัตถุดิบ',
            sorter: (a, b) => a.material_name.localeCompare(b.material_name, 'th'),
            render: (_, line) => (
              <>
                <div>{line.material_name}</div>
                <Typography.Text type="secondary">{line.material_code}</Typography.Text>
              </>
            ),
          },
          {
            title: 'ปริมาณ',
            align: 'right',
            render: (_, line) => `${formatQuantity(line.quantity)} ${line.unit_code}`,
          },
          {
            title: 'Yield',
            align: 'right',
            render: (_, line) =>
              line.yield_factor == null || Number(line.yield_factor) === 1 ? '-' : formatQuantity(line.yield_factor),
          },
          {
            title: 'ใช้จริง (หน่วยฐาน)',
            align: 'right',
            sorter: (a, b) => num(a.base_quantity) - num(b.base_quantity),
            render: (_, line) => `${formatQuantity(line.base_quantity)} ${line.base_unit}`,
          },
          {
            title: 'ราคา/หน่วยฐาน',
            align: 'right',
            sorter: (a, b) => num(a.unit_price) - num(b.unit_price),
            render: (_, line) => (line.unit_price == null ? '-' : formatQuantity(line.unit_price)),
          },
          {
            title: 'ราคามีผล',
            render: (_, line) =>
              line.missing_reason ? <Tag color="red">{line.missing_reason}</Tag> : formatDate(line.price_effective_at),
          },
          {
            title: 'ต้นทุน',
            align: 'right',
            sorter: (a, b) => num(a.line_cost) - num(b.line_cost),
            render: (_, line) => <Typography.Text strong>{formatMoney(line.line_cost)}</Typography.Text>,
          },
          {
            title: '% ของต้นทุน',
            align: 'right',
            width: 120,
            sorter: (a, b) => num(a.line_cost) - num(b.line_cost),
            render: (_, line) =>
              linesTotal > 0 && line.line_cost != null ? `${((num(line.line_cost) / linesTotal) * 100).toFixed(1)}%` : '-',
          },
        ]}
      />
    </>
  )
}
