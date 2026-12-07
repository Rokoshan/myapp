import { CopyOutlined, EditOutlined, EyeOutlined, PlusOutlined } from '@ant-design/icons'
import {
  App,
  Breadcrumb,
  Button,
  Card,
  DatePicker,
  Descriptions,
  Empty,
  Flex,
  Space,
  Spin,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import dayjs from 'dayjs'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import type { RecipeDetail, RecipeVersionSummary } from '../../api/types'
import { usePermission } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDate, formatDateTime, formatQuantity, recipeTypeLabel, statusLabel } from '../../lib/format'
import { BranchSelect } from '../branches/BranchSelect'
import { useCopyVersion, useRecipe, useRecipeCost } from './api'
import { CostView } from './CostView'
import { DiscardModal, PublishModal } from './VersionModals'

export function RecipeDetailPage() {
  const canEdit = usePermission('recipes.edit')
  const canPublish = usePermission('recipes.publish')
  const recipeId = Number(useParams().recipeId)
  const { message } = App.useApp()
  const navigate = useNavigate()
  const { data: recipe, isLoading, error } = useRecipe(recipeId)
  const copy = useCopyVersion()
  const [publishing, setPublishing] = useState<RecipeVersionSummary | null>(null)
  const [discarding, setDiscarding] = useState<RecipeVersionSummary | null>(null)

  if (isLoading) return <Spin size="large" style={{ display: 'block', margin: 48 }} />
  if (!recipe) return <ErrorAlert error={error ?? new Error('ไม่พบสูตร')} />

  const versions = [...recipe.versions].sort((a, b) => b.version_no - a.version_no)
  const draft = versions.find((v) => v.status === 'DRAFT')
  const latestPublished = versions.find((v) => v.status === 'PUBLISHED')
  const today = dayjs().format('YYYY-MM-DD')

  const copyVersion = async (version: RecipeVersionSummary) => {
    try {
      const created = await copy.mutateAsync(version.id)
      message.success(`คัดลอก V${version.version_no} เป็น V${created.version_no} (ร่าง)`)
      navigate(`/recipe-versions/${created.id}`)
    } catch (e) {
      message.error(errorMessage(e))
    }
  }

  const newDraft = () => {
    if (draft) navigate(`/recipe-versions/${draft.id}`)
    else if (latestPublished) void copyVersion(latestPublished)
    else navigate(`/recipes/${recipe.id}/versions/new`)
  }

  return (
    <>
      <Breadcrumb
        style={{ marginBottom: 16 }}
        items={[{ title: <Link to="/recipes">สูตรอาหาร</Link> }, { title: recipe.recipe_code }]}
      />

      <Card
        title={
          <Space>
            {recipe.recipe_code}
            <Tag color={recipe.recipe_type === 'CENTRAL_KITCHEN' ? 'blue' : 'purple'}>
              {recipeTypeLabel[recipe.recipe_type]}
            </Tag>
            {!recipe.is_active && <Tag>ปิดใช้งาน</Tag>}
          </Space>
        }
        extra={
          canEdit && <Button type="primary" icon={draft ? <EditOutlined /> : <PlusOutlined />} loading={copy.isPending} onClick={newDraft}>
            {draft ? `แก้ร่าง V${draft.version_no}` : 'สร้างเวอร์ชันใหม่'}
          </Button>
        }
        style={{ marginBottom: 16 }}
      >
        <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 4 }}>
          <Descriptions.Item label="ชื่อล่าสุด">{versions[0]?.recipe_name ?? '-'}</Descriptions.Item>
          <Descriptions.Item label="สาขา">{recipe.branch_key ?? 'มาตรฐาน (ทุกสาขา)'}</Descriptions.Item>
          <Descriptions.Item label="วัตถุดิบที่ได้">{recipe.output_material_code ?? 'เมนูอาหาร'}</Descriptions.Item>
          <Descriptions.Item label="สร้างโดย">
            {recipe.created_by} ({formatDateTime(recipe.created_at)})
          </Descriptions.Item>
        </Descriptions>
      </Card>

      <Card title="ประวัติเวอร์ชัน" style={{ marginBottom: 16 }}>
        <Table<RecipeVersionSummary>
          rowKey="id"
          size="small"
          pagination={false}
          dataSource={versions}
          scroll={{ x: 1000 }}
          locale={{ emptyText: <Empty description="ยังไม่มีเวอร์ชัน" /> }}
          columns={[
            { title: 'เวอร์ชัน', dataIndex: 'version_no', render: (n: number) => `V${n}`, width: 80 },
            { title: 'ชื่อสูตร', dataIndex: 'recipe_name' },
            {
              title: 'สถานะ',
              dataIndex: 'status',
              render: (_, v) => {
                const s = statusLabel[v.status]
                const upcoming = v.status === 'PUBLISHED' && v.effective_from! > today
                return <Tag color={upcoming ? 'cyan' : s.color}>{upcoming ? 'รอมีผล' : s.text}</Tag>
              },
            },
            { title: 'มีผลตั้งแต่', dataIndex: 'effective_from', render: formatDate },
            {
              title: 'ผลผลิต',
              render: (_, v) => `${formatQuantity(v.output_quantity)} ${v.output_unit_code}`,
            },
            {
              title: 'หมายเหตุ',
              render: (_, v) => (
                <Typography.Text type="secondary" ellipsis style={{ maxWidth: 240 }}>
                  {v.status === 'DISCARDED' ? `ยกเลิก: ${v.discard_reason ?? ''}` : (v.change_note ?? '')}
                </Typography.Text>
              ),
            },
            {
              title: 'อัปเดต',
              render: (_, v) => formatDateTime(v.discarded_at ?? v.published_at ?? v.created_at),
            },
            {
              title: '',
              fixed: 'right',
              render: (_, v) => (
                <Space size={4}>
                  <Tooltip title={v.status === 'DRAFT' && canEdit ? 'แก้ไข' : 'ดู'}>
                    <Button
                      size="small"
                      icon={v.status === 'DRAFT' && canEdit ? <EditOutlined /> : <EyeOutlined />}
                      onClick={() => navigate(`/recipe-versions/${v.id}`)}
                    />
                  </Tooltip>
                  {canEdit && v.status !== 'DRAFT' && (
                    <Tooltip title={draft ? 'มีร่างอยู่แล้ว' : 'คัดลอกเป็นร่างใหม่'}>
                      <Button size="small" icon={<CopyOutlined />} disabled={!!draft} onClick={() => copyVersion(v)} />
                    </Tooltip>
                  )}
                  {canPublish && v.status === 'DRAFT' && (
                    <Button size="small" type="primary" onClick={() => setPublishing(v)}>
                      Publish
                    </Button>
                  )}
                  {canPublish && (v.status === 'DRAFT' || (v.status === 'PUBLISHED' && v.effective_from! > today)) && (
                    <Button size="small" danger onClick={() => setDiscarding(v)}>
                      ยกเลิก
                    </Button>
                  )}
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <CostLookup recipe={recipe} hasPublished={!!latestPublished} />

      <PublishModal version={publishing} onClose={() => setPublishing(null)} />
      <DiscardModal version={discarding} onClose={() => setDiscarding(null)} />
    </>
  )
}

function CostLookup({ recipe, hasPublished }: { recipe: RecipeDetail; hasPublished: boolean }) {
  const [date, setDate] = useState(dayjs())
  const isKitchen = recipe.recipe_type === 'CENTRAL_KITCHEN'
  const [branch, setBranch] = useState<string | null>(recipe.branch_key)
  const dateText = date.format('YYYY-MM-DD')
  const { data, isFetching, error } = useRecipeCost(recipe.id, dateText, isKitchen ? null : branch, hasPublished)

  return (
    <Card
      title="ต้นทุนตามวันที่"
      extra={
        <Flex gap={8} wrap>
          <DatePicker value={date} allowClear={false} format="DD/MM/YYYY" onChange={(d) => d && setDate(d)} />
          {!isKitchen && <BranchSelect value={branch} onChange={setBranch} disabled={!!recipe.branch_key} />}
        </Flex>
      }
    >
      {!hasPublished ? (
        <Empty description="ยังไม่มีเวอร์ชันที่ Publish" />
      ) : isFetching && !data ? (
        <Spin />
      ) : error ? (
        <ErrorAlert error={error} />
      ) : data ? (
        <CostView cost={data} />
      ) : null}
    </Card>
  )
}
