import { DownloadOutlined, UploadOutlined } from '@ant-design/icons'
import { useMutation } from '@tanstack/react-query'
import { Alert, Button, Card, Popconfirm, Space, Table, Tag, Typography, Upload } from 'antd'
import { useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'

const endpoint = '/api/v1/ending-mockup'

interface Snapshot {
  ending_date: string
  branchkey: string
  branch_name: string | null
  rows: number
  status: 'ready' | 'saved' | 'final'
  unpriced: number
}

interface ImportResult {
  items: Snapshot[]
  errors: string[]
  committed: boolean
  email_status?: 'sent' | 'summary_only' | 'failed'
  price_issues?: PriceIssue[]
}

interface PriceIssue {
  ending_date: string
  branchkey: string
  material_code: string
  material_name: string
  unit: string
  reason: string
  detail: string
}

export function EndingMockupImportPage() {
  const [file, setFile] = useState<File | null>(null)
  const preview = useMutation({
    mutationFn: (selected: File) => api.upload<ImportResult>(`${endpoint}/import/preview`, selected),
  })
  const commit = useMutation({
    mutationFn: (selected: File) => api.upload<ImportResult>(`${endpoint}/import/commit`, selected),
  })
  const template = useMutation({
    mutationFn: () => api.download(`${endpoint}/template.xlsx`, 'ending_mockup_template.xlsx'),
  })
  const busy = preview.isPending || commit.isPending
  const result = commit.data ?? preview.data
  const canSave = file && preview.data && !preview.data.errors.length && preview.data.items.length && !commit.data

  return (
    <Card title="Ending Mockup · นำเข้าจาก Excel">
      <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
        <Typography.Paragraph>
          ใช้ไฟล์ .xlsx เดียวสำหรับหลายสาขาและหลายงวด ระบุเดือนและปี ค.ศ. ของยอดสิ้นงวด
          ระบบจะแทนข้อมูลทั้งชุดเฉพาะสาขาและงวดในไฟล์ และไม่แทนใบยกยอดจริง
        </Typography.Paragraph>
        <Space wrap>
          <Button icon={<DownloadOutlined />} loading={template.isPending} onClick={() => template.mutate()}>
            ดาวน์โหลดเทมเพลต
          </Button>
          <Upload accept=".xlsx" maxCount={1} showUploadList={false} disabled={busy} beforeUpload={(selected) => {
            setFile(selected)
            commit.reset()
            preview.mutate(selected)
            return Upload.LIST_IGNORE
          }}>
            <Button icon={<UploadOutlined />} loading={preview.isPending} disabled={busy}>เลือกและตรวจไฟล์</Button>
          </Upload>
          {file && <Typography.Text>{file.name}</Typography.Text>}
          <Popconfirm title="ยืนยันการแทนที่ Ending Mockup"
            description="ข้อมูลในไฟล์จะเข้าแทนชุดเดิมของสาขาและงวดที่ระบุ"
            onConfirm={() => { if (file) commit.mutate(file) }}>
            <Button type="primary" loading={commit.isPending} disabled={busy || !canSave}>ยืนยันนำเข้า</Button>
          </Popconfirm>
        </Space>
        {template.error && <ErrorAlert error={template.error} />}
        {preview.error && <ErrorAlert error={preview.error} />}
        {commit.error && <ErrorAlert error={commit.error} />}
        {result && <>
          {result.errors.length > 0 && <Alert type="error" showIcon title="แก้ไขไฟล์ก่อนนำเข้า"
            description={<ul style={{ maxHeight: 180, overflowY: 'auto' }}>
              {result.errors.map((error, index) => <li key={index}>{error}</li>)}
            </ul>} />}
          {result.committed && <Alert type="success" showIcon
            title={`บันทึก ${result.items.filter((row) => row.status === 'saved').length} ชุด · ข้าม ${result.items.filter((row) => row.status === 'final').length} ชุด`}
            description="P&L รวมเฉพาะรายการที่มีต้นทุน สามารถนำเข้าใหม่หลังแก้ไขต้นทุนของรายการที่ขาดได้" />}
          {result.email_status === 'sent' && <Alert type="info" showIcon title="ส่งอีเมลสรุปแล้ว" />}
          {result.email_status === 'summary_only' && <Alert type="warning" showIcon
            title="ส่งอีเมลสรุปแล้ว แต่สร้าง PDF ไม่สำเร็จ" />}
          {result.email_status === 'failed' && <Alert type="warning" showIcon
            title="ส่งอีเมลสรุปไม่สำเร็จ แต่ผลการนำเข้าไม่เปลี่ยนแปลง" />}
          <Table<Snapshot> size="small" rowKey={(row) => `${row.ending_date}/${row.branchkey}`}
            dataSource={result.items}
            columns={[
              { title: 'งวด (ค.ศ.)', dataIndex: 'ending_date', render: (date: string) => date.slice(0, 7) },
              { title: 'สาขา', render: (_, row) => `${row.branchkey} ${row.branch_name ?? ''}` },
              { title: 'รายการหลังตัดยอดศูนย์', dataIndex: 'rows' },
              { title: 'สถานะ', render: (_, row) => row.status === 'final' ? <Tag>ข้าม: ใบยกยอดจริง</Tag>
                : row.status === 'ready' ? <Tag>รอยืนยัน</Tag>
                  : row.unpriced ? <Tag color="warning">บันทึกแล้ว · ตีราคาไม่ครบ {row.unpriced} รายการ</Tag>
                    : <Tag color="success">บันทึกแล้ว</Tag> },
            ]} />
          {!!result.price_issues?.length && <Table<PriceIssue> size="small"
            title={() => `รายการที่ตีราคาต้นทุนไม่ได้ (${result.price_issues?.length ?? 0})`}
            rowKey={(row) => `${row.ending_date}/${row.branchkey}/${row.material_code}/${row.unit}`}
            dataSource={result.price_issues}
            columns={[
              { title: 'งวด (ค.ศ.)', dataIndex: 'ending_date', render: (date: string) => date.slice(0, 7) },
              { title: 'สาขา', dataIndex: 'branchkey' },
              { title: 'รหัสสินค้า', dataIndex: 'material_code' },
              { title: 'ชื่อสินค้า', dataIndex: 'material_name' },
              { title: 'หน่วย', dataIndex: 'unit' },
              { title: 'สาเหตุ', render: (_, row) => row.detail ? `${row.reason}: ${row.detail}` : row.reason },
            ]} />}
        </>}
      </Space>
    </Card>
  )
}
