import { CheckSquareOutlined, PlusOutlined } from '@ant-design/icons'
import { Alert, Button, Card, Input, Radio, Select, Space, Table, Tag, Typography } from 'antd'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import type { RecipeSummary, RecipeType } from '../../api/types'
import { usePermission, useRecipeScopes } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { ScopeToggle } from '../../components/ScopeToggle'
import { formatDate, formatDateTime } from '../../lib/format'
import { useDebouncedValue } from '../../lib/useDebouncedValue'
import { BranchSelect } from '../branches/BranchSelect'
import { useRecipes, type RecipeStatusFilter } from './api'
import { BulkPublishModal } from './BulkPublishModal'
import { CreateRecipeModal } from './CreateRecipeModal'

// undefined = every recipe, null = standard (all-branch) recipes, string = one branch.
type BranchFilter = string | null | undefined

export function RecipeListPage() {
  const canEdit = usePermission('recipes.edit')
  const canPublish = usePermission('recipes.publish')
  const scopes = useRecipeScopes()
  const [params, setParams] = useSearchParams()
  const requested = params.get('type') as RecipeType | null
  const recipeType = requested && scopes.includes(requested) ? requested : scopes[0]
  const [search, setSearch] = useState('')
  const q = useDebouncedValue(search, 300)
  const [branch, setBranch] = useState<BranchFilter>()
  const [status, setStatus] = useState<RecipeStatusFilter>()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [createOpen, setCreateOpen] = useState(false)
  const [publishOpen, setPublishOpen] = useState(false)
  const isBranch = recipeType === 'BRANCH'

  const { data, isFetching, error } = useRecipes({
    q,
    recipe_type: recipeType,
    branch_key: isBranch ? branch : undefined,
    status,
    page,
    page_size: pageSize,
  })

  if (!recipeType) {
    return <Alert type="warning" showIcon title="บัญชีนี้ยังไม่ได้รับสิทธิ์ข้อมูลครัวกลางหรือสาขา" />
  }

  return (
    <Card
      title="สูตรอาหาร"
      extra={
        <Space>
          {canPublish && <Button icon={<CheckSquareOutlined />} onClick={() => setPublishOpen(true)}>
            อนุมัติร่าง
          </Button>}
          {canEdit && <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            สร้างสูตรใหม่
          </Button>}
        </Space>
      }
    >
      <Space wrap style={{ marginBottom: 16 }}>
        <ScopeToggle
          scopes={scopes}
          value={recipeType}
          onChange={(value) => {
            setParams({ type: value }, { replace: true })
            setBranch(undefined)
            setPage(1)
          }}
        />
        <Input.Search
          allowClear
          placeholder="ค้นหารหัส / ชื่อสูตร / วัตถุดิบที่ได้"
          style={{ width: 320 }}
          value={search}
          onChange={(e) => {
            setSearch(e.target.value)
            setPage(1)
          }}
        />
        {isBranch && (
          <Select<'ALL' | 'STANDARD' | 'BRANCH'>
            style={{ width: 170 }}
            value={branch === undefined ? 'ALL' : branch === null ? 'STANDARD' : 'BRANCH'}
            options={[
              { value: 'ALL', label: 'ทุกสาขา/มาตรฐาน' },
              { value: 'STANDARD', label: 'เฉพาะสูตรมาตรฐาน' },
              { value: 'BRANCH', label: 'เลือกสาขา' },
            ]}
            onChange={(v) => {
              setBranch(v === 'ALL' ? undefined : v === 'STANDARD' ? null : '')
              setPage(1)
            }}
          />
        )}
        {isBranch && typeof branch === 'string' && (
          <BranchSelect
            allowAll={false}
            value={branch || undefined}
            onChange={(v) => {
              setBranch(v ?? '')
              setPage(1)
            }}
          />
        )}
        <Radio.Group
          optionType="button"
          value={status ?? 'ALL'}
          options={[
            { value: 'ALL', label: 'ทั้งหมด' },
            { value: 'DRAFT', label: 'มีร่าง' },
            { value: 'COMPLETE', label: 'สมบูรณ์' },
          ]}
          onChange={(e) => {
            setStatus(e.target.value === 'ALL' ? undefined : e.target.value)
            setPage(1)
          }}
        />
      </Space>

      <ErrorAlert error={error} />

      <Table<RecipeSummary>
        rowKey="id"
        loading={isFetching}
        dataSource={data?.items}
        scroll={{ x: 1000 }}
        pagination={{
          current: page,
          pageSize,
          total: data?.total,
          showSizeChanger: true,
          showTotal: (total) => `ทั้งหมด ${total} สูตร`,
          onChange: (p, s) => {
            setPage(s === pageSize ? p : 1)
            setPageSize(s)
          },
        }}
        columns={[
          {
            title: 'รหัสสูตร',
            dataIndex: 'recipe_code',
            render: (code: string, row) => <Link to={`/recipes/${row.id}`}>{code}</Link>,
          },
          {
            title: 'ชื่อสูตร',
            dataIndex: 'recipe_name',
            render: (name: string | null) => name ?? <Typography.Text type="secondary">(ยังไม่มีเวอร์ชัน)</Typography.Text>,
          },
          ...(isBranch
            ? [{ title: 'สาขา', dataIndex: 'branch_key', render: (b: string | null) => b ?? 'มาตรฐาน' }]
            : []),
          {
            title: 'วัตถุดิบที่ได้',
            dataIndex: 'output_material_code',
            render: (code: string | null) => code ?? <Typography.Text type="secondary">เมนูอาหาร</Typography.Text>,
          },
          {
            title: 'เวอร์ชันปัจจุบัน',
            render: (_, row) =>
              row.current_version_no ? `V${row.current_version_no} (${formatDate(row.current_effective_from)})` : '-',
          },
          {
            title: 'สถานะ',
            render: (_, row) => (
              <Space size={4}>
                {!row.is_active && <Tag>ปิดใช้งาน</Tag>}
                {row.draft_version_id && <Tag color="gold">มีร่าง</Tag>}
              </Space>
            ),
          },
          { title: 'แก้ไขล่าสุด', dataIndex: 'updated_at', render: formatDateTime },
        ]}
      />

      <CreateRecipeModal open={createOpen} defaultType={recipeType} onClose={() => setCreateOpen(false)} />
      {canPublish && <BulkPublishModal key={recipeType} open={publishOpen} scopes={scopes} defaultType={recipeType}
        onClose={() => setPublishOpen(false)} />}
    </Card>
  )
}
