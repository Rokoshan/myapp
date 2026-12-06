import { DownloadOutlined, InboxOutlined, ReloadOutlined } from '@ant-design/icons'
import { Alert, Button, Card, Popconfirm, Space, Table, Tag, Typography, Upload } from 'antd'
import { useState } from 'react'
import { Link } from 'react-router'
import type { RecipeImportItem, RecipeImportResult, RecipeType } from '../../api/types'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatMoney, recipeTypeLabel } from '../../lib/format'
import { useDownloadImportTemplate, useImportCommit, useImportPreview } from './api'

const actionLabel = {
  CREATE_RECIPE: { text: 'สูตรใหม่', color: 'blue' },
  NEW_VERSION: { text: 'เวอร์ชันใหม่', color: 'cyan' },
} as const

export function RecipeImportPage() {
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<RecipeImportResult | null>(null)
  const template = useDownloadImportTemplate()
  const preview = useImportPreview()
  const commit = useImportCommit()

  const check = (selected: File) => {
    setFile(selected)
    setResult(null)
    commit.reset()
    preview.mutate(selected, { onSuccess: setResult })
  }

  const committed = result?.committed ?? false

  return (
    <Card
      title="นำเข้าสูตรจาก Excel"
      extra={
        <Button icon={<DownloadOutlined />} loading={template.isPending} onClick={() => template.mutate()}>
          ดาวน์โหลด Template
        </Button>
      }
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        title="ไฟล์ .xlsx มี 2 Sheet: recipes (หนึ่งแถวต่อสูตร) และ ingredients (วัตถุดิบของแต่ละสูตร)"
        description="ระบบจะตรวจไฟล์และคำนวณต้นทุนตาม effective_from (ว่าง = วันนี้) ก่อน เมื่อยืนยันจะสร้างเป็นร่าง (Draft) เท่านั้น สูตรที่มีข้อผิดพลาดจะถูกข้าม แล้วจึงตรวจและ Publish ร่างจากหน้าสูตรตามปกติ"
      />

      <Upload.Dragger
        accept=".xlsx"
        maxCount={1}
        showUploadList={false}
        disabled={preview.isPending || commit.isPending}
        beforeUpload={(selected) => {
          check(selected)
          return false
        }}
      >
        <p className="ant-upload-drag-icon">
          <InboxOutlined />
        </p>
        <p className="ant-upload-text">คลิกหรือลากไฟล์ Excel (.xlsx) มาวางที่นี่</p>
        {file && <p className="ant-upload-hint">ไฟล์: {file.name}</p>}
      </Upload.Dragger>

      <div style={{ marginTop: 16 }}>
        <ErrorAlert error={preview.error ?? commit.error ?? template.error} />
      </div>

      {result && (
        <>
          <Space wrap style={{ marginBottom: 16, width: '100%', justifyContent: 'space-between' }}>
            <Space>
              <Typography.Text strong>{committed ? 'ผลการบันทึก' : 'ผลการตรวจ'}</Typography.Text>
              <Tag>ทั้งหมด {result.total}</Tag>
              <Tag color="green">{committed ? 'สร้างร่างแล้ว' : 'พร้อมนำเข้า'} {result.valid}</Tag>
              {result.invalid > 0 && <Tag color="red">{committed ? 'ไม่ได้บันทึก' : 'มีข้อผิดพลาด'} {result.invalid}</Tag>}
            </Space>
            <Space>
              <Button icon={<ReloadOutlined />} disabled={!file || commit.isPending} onClick={() => file && check(file)}>
                ตรวจใหม่
              </Button>
              {!committed && (
                <Popconfirm
                  title={`สร้างร่าง ${result.valid} สูตร?`}
                  description={result.invalid > 0 ? `สูตรที่มีข้อผิดพลาด ${result.invalid} สูตรจะถูกข้าม` : undefined}
                  okText="ยืนยัน"
                  cancelText="ยกเลิก"
                  disabled={result.valid === 0}
                  onConfirm={() => file && commit.mutate(file, { onSuccess: setResult })}
                >
                  <Button type="primary" disabled={result.valid === 0} loading={commit.isPending}>
                    สร้างร่าง {result.valid} สูตร
                  </Button>
                </Popconfirm>
              )}
            </Space>
          </Space>

          <Table<RecipeImportItem>
            rowKey="row"
            size="small"
            dataSource={result.items}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
            scroll={{ x: 1200 }}
            columns={[
              { title: 'แถว', dataIndex: 'row', width: 60 },
              {
                title: 'รหัสสูตร',
                dataIndex: 'recipe_code',
                render: (code: string | null, row) =>
                  row.recipe_id ? <Link to={`/recipes/${row.recipe_id}`}>{code}</Link> : (code ?? '-'),
              },
              { title: 'ชื่อสูตร', dataIndex: 'recipe_name', render: (name: string | null) => name ?? '-' },
              {
                title: 'ประเภท',
                dataIndex: 'recipe_type',
                render: (type: RecipeType | null) =>
                  type && recipeTypeLabel[type] ? (
                    <Tag color={type === 'CENTRAL_KITCHEN' ? 'blue' : 'purple'}>{recipeTypeLabel[type]}</Tag>
                  ) : (
                    '-'
                  ),
              },
              { title: 'สาขา', dataIndex: 'branch_key', render: (b: string | null) => b ?? 'มาตรฐาน' },
              {
                title: 'วัตถุดิบที่ได้',
                dataIndex: 'output_material_code',
                render: (code: string | null) => code ?? <Typography.Text type="secondary">เมนูอาหาร</Typography.Text>,
              },
              { title: 'วัตถุดิบ', dataIndex: 'ingredient_count', align: 'right' },
              { title: 'เสนอวันที่มีผล', dataIndex: 'effective_from', render: formatDate },
              {
                title: 'ต้นทุน (ตัวอย่าง)',
                render: (_, row) => {
                  if (!row.cost) return '-'
                  return (
                    <div>
                      <div>
                        รวม {formatMoney(row.cost.total_cost)} · ต่อ {row.cost.output_unit_code}{' '}
                        {formatMoney(row.cost.unit_cost)}
                      </div>
                      {!row.cost.is_complete && (
                        <Typography.Text type="warning">ไม่มีราคา: {row.cost.missing.join(', ')}</Typography.Text>
                      )}
                    </div>
                  )
                },
              },
              {
                title: 'ผล',
                render: (_, row) => {
                  if (row.errors.length > 0) {
                    return (
                      <Typography.Text type="danger" style={{ whiteSpace: 'pre-line' }}>
                        {row.errors.join('\n')}
                      </Typography.Text>
                    )
                  }
                  return (
                    <Space size={4}>
                      {row.action && <Tag color={actionLabel[row.action].color}>{actionLabel[row.action].text}</Tag>}
                      {row.version_id && <Link to={`/recipe-versions/${row.version_id}`}>เปิดร่าง</Link>}
                    </Space>
                  )
                },
              },
            ]}
          />
        </>
      )}
    </Card>
  )
}
