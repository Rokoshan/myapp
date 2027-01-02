import { useQuery } from '@tanstack/react-query'
import { Alert, Descriptions, Flex, Modal, Select, Space, Table, Tag, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatQuantity } from '../../lib/format'
import type { UnitMode } from './StockInsightTabs'

const PATH = '/api/v1/stock-report/material'
const OPENING = 'ใบยกยอดสินค้า'

interface LedgerLine {
  kind: 'opening' | 'in' | 'out'
  day: string
  document_no: string | null
  document_ref: string | null
  document_type: string
  from_branch: string | null
  branch: string
  to_branch: string | null
  unit: string | null
  unit_quantity: string
  quantity: string | null
  balance: string
  issue: string | null
}
interface MaterialLedger {
  branch_name: string
  material_code: string
  material_name: string | null
  base_unit: string | null
  display_unit: string | null
  display_factor: string | null
  opening_date: string
  closing_date: string
  opening: string
  expected_closing: string
  has_closing: boolean
  closing_source: 'actual' | 'mockup' | null
  actual_closing: string | null
  unconverted_count: number
  lines: LedgerLine[]
}
interface Props {
  year: number
  month: number
  branchKey?: string
  materialCode?: string
  mode: UnitMode
  onClose: () => void
}

export function MaterialLedgerModal({ year, month, branchKey, materialCode, onClose, mode: pageMode }: Props) {
  const [type, setType] = useState<string>()
  const [mode, setMode] = useState<UnitMode>(pageMode)
  const ledger = useQuery({
    queryKey: ['stock-report', 'material', year, month, branchKey, materialCode],
    queryFn: () => api.get<MaterialLedger>(
      `${PATH}?year=${year}&month=${month}&branch_key=${branchKey}&material_code=${encodeURIComponent(materialCode ?? '')}`),
    enabled: !!branchKey && !!materialCode,
  })
  const data = ledger.data
  const display = mode === 'display' && !!data?.display_factor
  const unit = (display ? data?.display_unit : data?.base_unit) ?? '-'
  const convert = (value: string | null) => (value == null || !display ? value
    : String(Math.round((Number(value) / Number(data!.display_factor)) * 1000) / 1000))
  const types = useMemo(() => [...new Set((data?.lines ?? []).map((line) => line.document_type))], [data])
  const lines = useMemo(() => (data?.lines ?? []).map((line, index) => ({ ...line, no: index + 1 }))
    .filter((line) => !type || line.document_type === type), [data, type])

  const columns: ColumnsType<LedgerLine & { no: number }> = [
    { title: '#', dataIndex: 'no', width: 50, align: 'center' },
    { title: 'วันที่เอกสาร', dataIndex: 'day', width: 105,
      render: (value: string, _, index) => (index > 0 && lines[index - 1].day === value ? '' : formatDate(value)) },
    { title: 'จากคลัง', dataIndex: 'from_branch', width: 130, render: (value: string | null) => value ?? '' },
    { title: 'คลัง', dataIndex: 'branch', width: 130 },
    { title: 'ถึงคลัง', dataIndex: 'to_branch', width: 130, render: (value: string | null) => value ?? '' },
    { title: 'เลขที่เอกสาร', key: 'document', render: (_, line) => {
      const text = line.document_no ? `${line.document_no}(${line.document_type})` : line.document_type
      return (
        <Space size={4} wrap>
          {line.document_ref ? <Tooltip title={`อ้างอิง ${line.document_ref}`}>{text}</Tooltip> : text}
          {line.document_no === null && <Tag>คำนวณจากสูตร</Tag>}
        </Space>
      )
    } },
    { title: 'จำนวน', key: 'quantity', align: 'right', width: 110, render: (_, line) => {
      const value = convert(line.quantity)
      if (value == null) {
        return <Tooltip title={`${line.issue ?? ''} (ในเอกสาร ${formatQuantity(line.unit_quantity)} ${line.unit ?? '-'})`}>
          <Typography.Text type="warning">ไม่นับ</Typography.Text>
        </Tooltip>
      }
      return <Typography.Text type={Number(value) < 0 ? 'danger' : undefined}>{formatQuantity(value)}</Typography.Text>
    } },
    { title: 'คงเหลือ', key: 'balance', align: 'right', width: 110, render: (_, line) => {
      const value = convert(line.balance)
      return <Typography.Text strong type={Number(value) < 0 ? 'danger' : undefined}>{formatQuantity(value)}</Typography.Text>
    } },
    { title: 'หน่วยนับ', key: 'unit', width: 90, render: (_, line) => (
      <Space size={4}>
        {unit}
        {line.issue && line.quantity != null && <Tooltip title={line.issue}><Tag color="orange">!</Tag></Tooltip>}
      </Space>
    ) },
  ]

  const difference = data?.actual_closing == null ? null : String(Number(data.actual_closing) - Number(data.expected_closing))
  return (
    <Modal open={!!materialCode} onCancel={onClose} footer={null} width={1150} destroyOnHidden
      title={`แสดงความเคลื่อนไหววัตถุดิบ · ${materialCode ?? ''} : ${data?.material_name ?? ''}`}>
      <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
        <Flex wrap gap="middle" align="center">
          <Select allowClear placeholder="เลือกชนิดเอกสาร (ทั้งหมด)" style={{ width: 280 }} value={type} onChange={setType}
            aria-label="ชนิดเอกสาร" options={types.map((value) => ({ value, label: value }))} />
          <Select<UnitMode> style={{ width: 220 }} value={mode} onChange={setMode} aria-label="หน่วยที่แสดง" options={[
            { value: 'display', label: `หน่วยแสดงผล (${data?.display_unit ?? 'สั่ง'})`, disabled: !!data && !data.display_factor },
            { value: 'base', label: `หน่วยฐาน (${data?.base_unit ?? '-'})` },
          ]} />
          {data && <Typography.Text type="secondary" style={{marginLeft: 'auto'}}>{data.branch_name} · {formatDate(data.opening_date)} – {formatDate(data.closing_date)}</Typography.Text>}
        </Flex>
        {ledger.error && <ErrorAlert error={ledger.error} />}
        {!!data?.unconverted_count && (
          <Alert type="warning" showIcon message={`มี ${data.unconverted_count} รายการที่แปลงเป็นหน่วยฐานไม่ได้ จึงไม่นับในยอดคงเหลือ`} />
        )}
        <Table<LedgerLine & { no: number }> rowKey="no" size="small" bordered loading={ledger.isFetching}
          dataSource={lines} columns={columns} pagination={false} scroll={{ y: 520 }}
          rowClassName={(line) => (line.document_type === OPENING ? 'ant-table-row-selected' : '')} />
        {data && (
          <Descriptions size="small" bordered column={4} items={[
            { key: 'opening', label: 'ยกยอดต้นเดือน', children: `${formatQuantity(convert(data.opening))} ${unit}` },
            { key: 'expected', label: 'คงเหลือตามคำนวณ', children: `${formatQuantity(convert(data.expected_closing))} ${unit}` },
            { key: 'actual', label: data.closing_source === 'mockup' ? 'ยกยอดเดือนถัดไป (Mock Up)' : 'ยกยอดเดือนถัดไป',
              children: data.has_closing ? `${formatQuantity(convert(data.actual_closing))} ${unit}` : 'ยังไม่มีใบยกยอด' },
            { key: 'difference', label: 'ผลต่าง', children: (
              <Typography.Text type={Number(difference) < 0 ? 'danger' : undefined}>
                {data.has_closing ? `${formatQuantity(convert(difference))} ${unit}` : '-'}
              </Typography.Text>
            ) },
          ]} />
        )}
      </Space>
    </Modal>
  )
}
