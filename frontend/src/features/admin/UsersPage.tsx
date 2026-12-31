import { PlusOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Card, Checkbox, Form, Input, Modal, Radio, Select, Space, Switch, Table, Tag } from 'antd'
import { useState } from 'react'
import { api } from '../../api/client'
import type { Permission } from '../../auth/sessionStore'
import { useUser, wastePermissions, withdrawalPermissions } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'

interface Account { username: string; admin: boolean; active: boolean; permissions: Permission[]; waste_branches: string[]; stock_branches: string[] }
type RecipeLevel = 'none' | 'recipes.view' | 'recipes.edit' | 'recipes.publish'
interface Values {
  username: string
  password?: string
  admin: boolean
  active: boolean
  recipes: RecipeLevel
  extras: Permission[]
  scopes: Permission[]
  withdrawals: Permission[]
  waste: Permission[]
  waste_branches: string[]
  stock: boolean
  stock_branches: string[]
}

const PATH = '/api/v1/admin/users'
const recipeLevels: { value: RecipeLevel; label: string }[] = [
  { value: 'none', label: 'ไม่มีสิทธิ์' },
  { value: 'recipes.view', label: 'ดู' },
  { value: 'recipes.edit', label: 'ดู + แก้ไข' },
  { value: 'recipes.publish', label: 'ดู + แก้ไข + Publish' },
]
const extraOptions = [
  { value: 'material_cost.view', label: 'Material Cost (ราคาวัตถุดิบ)' },
  { value: 'food_cost.view', label: 'Food Cost (ต้นทุนอาหาร)' },
  { value: 'pnl.view', label: 'P&L (งบกำไรขาดทุนรายสาขา)' },
]
const scopeOptions = [
  { value: 'scope.central_kitchen', label: 'ครัวกลาง' },
  { value: 'scope.branch', label: 'สาขา' },
]
const withdrawalOptions = [
  { value: 'withdrawals.central_kitchen', label: 'Central Kitchen' },
  { value: 'withdrawals.branch', label: 'สาขา' },
]
const labels: Partial<Record<Permission, string>> = {
  'material_cost.view': 'Material Cost',
  'food_cost.view': 'Food Cost',
  'scope.central_kitchen': 'ครัวกลาง',
  'scope.branch': 'สาขา',
  'withdrawals.central_kitchen': 'ยอดเบิก CK',
  'withdrawals.branch': 'ยอดเบิกสาขา',
  'waste.central_kitchen': 'Waste CK',
  'waste.branch': 'Waste สาขา',
  'stock_movement.view': 'Stock Movement',
  'pnl.view': 'P&L',
}

function toValues(account: Account | null): Values {
  const has = (p: Permission) => account?.permissions.includes(p) ?? false
  return {
    username: account?.username ?? '',
    admin: account?.admin ?? false,
    active: account?.active ?? true,
    recipes: has('recipes.publish') ? 'recipes.publish' : has('recipes.edit') ? 'recipes.edit'
      : has('recipes.view') ? 'recipes.view' : 'none',
    extras: (['material_cost.view', 'food_cost.view', 'pnl.view'] as Permission[]).filter(has),
    scopes: account ? (['scope.central_kitchen', 'scope.branch'] as Permission[]).filter(has)
      : ['scope.central_kitchen', 'scope.branch'],
    withdrawals: withdrawalPermissions.filter(has),
    waste: wastePermissions.filter(has),
    waste_branches: account?.waste_branches ?? [],
    stock: has('stock_movement.view'),
    stock_branches: account?.stock_branches ?? [],
  }
}

function UserModal({ account, open, onClose }: { account: Account | null; open: boolean; onClose: () => void }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const me = useUser()
  const [form] = Form.useForm<Values>()
  const branches = useQuery({ queryKey: ['waste-branches'],
    queryFn: () => api.get<{ code: string; name: string }[]>('/api/v1/waste/branches'), enabled: open })
  const isSelf = account?.username === me?.username
  const save = useMutation({
    mutationFn: (values: Values) => {
      const body = {
        admin: values.admin,
        active: values.active,
        permissions: [...(values.recipes === 'none' ? [] : [values.recipes]), ...values.extras, ...values.scopes,
          ...values.withdrawals, ...values.waste, ...(values.stock ? ['stock_movement.view' as Permission] : [])],
        waste_branches: values.waste_branches,
        stock_branches: values.stock_branches,
        password: values.password || null,
      }
      return account ? api.put<Account>(`${PATH}/${account.username}`, body)
        : api.post<Account>(PATH, { ...body, username: values.username })
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['admin-users'] })
      message.success('บันทึกผู้ใช้แล้ว')
      onClose()
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  return (
    <Modal title={account ? `แก้ไขผู้ใช้ ${account.username}` : 'เพิ่มผู้ใช้'} open={open} okText="บันทึก"
      cancelText="ยกเลิก" confirmLoading={save.isPending} destroyOnHidden onCancel={onClose}
      onOk={() => void form.validateFields().then((values) => save.mutate(values))}>
      <Form<Values> form={form} layout="vertical" preserve={false} initialValues={toValues(account)}>
        {!account && (
          <Form.Item name="username" label="Username" rules={[
            { required: true, message: 'กรุณาใส่ username' },
            { pattern: /^[A-Za-z0-9_.-]{1,64}$/, message: 'ใช้ได้เฉพาะ a-z 0-9 _ . - (ไม่เกิน 64 ตัว)' },
          ]}>
            <Input autoComplete="off" />
          </Form.Item>
        )}
        <Form.Item name="password" label={account ? 'ตั้ง Password ใหม่ (เว้นว่างถ้าไม่เปลี่ยน)' : 'Password'}
          rules={[{ required: !account, message: 'กรุณาใส่ password' },
            { min: 12, max: 256, message: 'Password ต้องมี 12-256 ตัวอักษร' }]}>
          <Input.Password autoComplete="new-password" />
        </Form.Item>
        <Space size={32}>
          <Form.Item name="admin" label="ผู้ดูแลระบบ (Admin)" valuePropName="checked"
            extra={isSelf ? 'ยกเลิกสิทธิ์ของตัวเองไม่ได้' : 'Admin ได้ทุกสิทธิ์'}>
            <Switch disabled={isSelf} />
          </Form.Item>
          <Form.Item name="active" label="เปิดใช้งาน" valuePropName="checked">
            <Switch disabled={isSelf} />
          </Form.Item>
        </Space>
        <Form.Item name="scopes" label="ขอบเขตข้อมูล" rules={[{ required: true, message: 'เลือกอย่างน้อย 1 ขอบเขต' }]}
          extra="กำหนดว่าเห็นสูตร / Food Cost ของครัวกลาง สาขา หรือทั้งสองอย่าง">
          <Checkbox.Group options={scopeOptions} />
        </Form.Item>
        <Form.Item name="recipes" label="สิทธิ์สูตรอาหาร (Recipes)">
          <Radio.Group optionType="button" buttonStyle="solid" options={recipeLevels} />
        </Form.Item>
        <Form.Item name="extras" label="เมนูอื่น">
          <Checkbox.Group options={extraOptions} />
        </Form.Item>
        <Form.Item name="withdrawals" label="ยอดเบิกวัตถุดิบ"
          extra="ดูรายงานยอดเบิกของ Central Kitchen และ/หรือสาขา (แยกจากสิทธิ์ Food Cost และขอบเขตข้อมูล)">
          <Checkbox.Group options={withdrawalOptions} />
        </Form.Item>
        <Form.Item name="waste" label="บันทึก Waste">
          <Checkbox.Group options={wastePermissions.map((value) => ({ value, label: labels[value] }))} />
        </Form.Item>
        <ErrorAlert error={branches.error} />
        <Form.Item name="waste_branches" label="สาขาที่เข้าถึงได้ใน Waste"
          extra="ผู้ใช้ทั่วไปต้องมีสิทธิ์ Waste สาขาและเลือกสาขาอย่างน้อยหนึ่งแห่งจึงจะบันทึกของสาขาได้">
          <Select mode="multiple" loading={branches.isFetching} disabled={branches.isError}
            options={branches.data?.filter((b) => b.code !== 'CK').map((b) => ({ value: b.code, label: b.name }))} />
        </Form.Item>
        <Form.Item name="stock" label="รายงาน Stock Movement" valuePropName="checked">
          <Checkbox>ดู Stock Movement ของสาขา</Checkbox>
        </Form.Item>
        <Form.Item name="stock_branches" label="สาขาที่ดู Stock Movement ได้"
          extra="ผู้ใช้ทั่วไปต้องมีสิทธิ์ Stock Movement และเลือกสาขาอย่างน้อยหนึ่งแห่ง (Admin เห็นทุกสาขา)">
          <Select mode="multiple" loading={branches.isFetching} disabled={branches.isError}
            options={branches.data?.filter((b) => b.code !== 'CK').map((b) => ({ value: b.code, label: b.name }))} />
        </Form.Item>
      </Form>
    </Modal>
  )
}

export function UsersPage() {
  const query = useQuery({ queryKey: ['admin-users'], queryFn: () => api.get<Account[]>(PATH) })
  const [editing, setEditing] = useState<Account | null>(null)
  const [open, setOpen] = useState(false)
  const show = (account: Account | null) => {
    setEditing(account)
    setOpen(true)
  }

  return (
    <>
      <section className="page-heading"><div className="eyebrow">ADMIN</div><h1>ผู้ใช้และสิทธิ์</h1>
        <p>กำหนดสิทธิ์และขอบเขตข้อมูลครัวกลาง / สาขาของแต่ละผู้ใช้ · สิทธิ์มีผลทันทีในคำขอถัดไป</p></section>
      <ErrorAlert error={query.error} />
      <Card extra={<Button type="primary" icon={<PlusOutlined />} onClick={() => show(null)}>เพิ่มผู้ใช้</Button>}>
        <Table<Account> rowKey="username" loading={query.isFetching} dataSource={query.data} pagination={false}
          columns={[
            { title: 'Username', dataIndex: 'username', render: (name: string, row) => (
              <Space>{name}{row.admin && <Tag color="volcano">Admin</Tag>}</Space>) },
            { title: 'สถานะ', dataIndex: 'active', render: (active: boolean) =>
              active ? <Tag color="green">ใช้งาน</Tag> : <Tag>ปิดใช้งาน</Tag> },
            { title: 'Recipes', render: (_, row) => recipeLevels.find((l) => l.value === toValues(row).recipes)?.label },
            { title: 'ขอบเขตข้อมูล / เมนูอื่น', render: (_, row) => (
              <Space size={4} wrap>{row.permissions.filter((p) => labels[p]).map((p) => (
                <Tag key={p} color={p.startsWith('scope.') ? 'blue' : p.startsWith('withdrawals.') ? 'cyan' : 'default'}>
                  {labels[p]}</Tag>))}</Space>) },
            { title: '', align: 'right', render: (_, row) => <Button size="small" onClick={() => show(row)}>แก้ไข</Button> },
          ]} />
      </Card>
      <UserModal key={editing?.username ?? 'new'} account={editing} open={open} onClose={() => setOpen(false)} />
    </>
  )
}
