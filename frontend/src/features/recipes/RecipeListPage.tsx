import { PlusOutlined } from '@ant-design/icons'
import { Button, Card, Input, Select, Space, Table, Tag, Typography } from 'antd'
import { useState } from 'react'
import { Link } from 'react-router'
import type { RecipeSummary, RecipeType } from '../../api/types'
import { usePermission } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatDateTime, recipeTypeLabel } from '../../lib/format'
import { useDebouncedValue } from '../../lib/useDebouncedValue'
import { BranchSelect } from '../branches/BranchSelect'
import { useRecipes } from './api'
import { CreateRecipeModal } from './CreateRecipeModal'

// undefined = every recipe, null = standard (all-branch) recipes, string = one branch.
type BranchFilter = string | null | undefined

export function RecipeListPage() {
  const canEdit = usePermission('recipes.edit')
  const [search, setSearch] = useState('')
  const q = useDebouncedValue(search, 300)
  const [recipeType, setRecipeType] = useState<RecipeType | undefined>()
  const [branch, setBranch] = useState<BranchFilter>()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [createOpen, setCreateOpen] = useState(false)

  const { data, isFetching, error } = useRecipes({
    q,
    recipe_type: recipeType,
    branch_key: branch,
    page,
    page_size: pageSize,
  })

  return (
    <Card
      title="สูตรอาหาร"
      extra={
        canEdit && <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
          สร้างสูตรใหม่
        </Button>
      }
    >
      <Space wrap style={{ marginBottom: 16 }}>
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
        <Select<RecipeType>
          allowClear
          placeholder="ทุกประเภท"
          style={{ width: 160 }}
          value={recipeType}
          options={[
            { value: 'CENTRAL_KITCHEN', label: recipeTypeLabel.CENTRAL_KITCHEN },
            { value: 'BRANCH', label: recipeTypeLabel.BRANCH },
          ]}
          onChange={(v) => {
            setRecipeType(v)
            setPage(1)
          }}
        />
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
        {typeof branch === 'string' && (
          <BranchSelect
            allowAll={false}
            value={branch || undefined}
            onChange={(v) => {
              setBranch(v ?? '')
              setPage(1)
            }}
          />
        )}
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
          {
            title: 'ประเภท',
            dataIndex: 'recipe_type',
            render: (type: RecipeType) => (
              <Tag color={type === 'CENTRAL_KITCHEN' ? 'blue' : 'purple'}>{recipeTypeLabel[type]}</Tag>
            ),
          },
          { title: 'สาขา', dataIndex: 'branch_key', render: (b: string | null) => b ?? 'มาตรฐาน' },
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

      <CreateRecipeModal open={createOpen} onClose={() => setCreateOpen(false)} />
    </Card>
  )
}
