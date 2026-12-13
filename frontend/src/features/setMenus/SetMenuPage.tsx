import { DeleteOutlined, EditOutlined, MinusCircleOutlined, PlusOutlined } from '@ant-design/icons'
import {
  Alert, App, AutoComplete, Button, Card, DatePicker, Form, Input, InputNumber, Modal, Popconfirm, Space, Switch,
  Table, Tag, Tooltip, Typography,
} from 'antd'
import dayjs from 'dayjs'
import { useMemo, useState } from 'react'
import { usePermission, useRecipeScopes, useUser } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDateTime, formatMoney, formatQuantity } from '../../lib/format'
import {
  type DetectedSet, type NotSet, type SetMenu, type SetMenuLine, useDeleteSetMenu, useDetectedSetMenus,
  useMarkNotSet, useNotSets, useSaveSetMenu, useSetMenus, useUnmarkNotSet,
} from './api'

interface FormValues {
  set_code: string
  set_name?: string
  note?: string
  is_active: boolean
  items: { product_code: string; choice_group?: string; quantity: number }[]
}
interface Editing { code?: string; values: FormValues }
interface CodeOption { value: string; label: string }

// A component received in at least 95% of the sets is treated as always included; the rest become options.
function fromDetected(set: DetectedSet): FormValues {
  return {
    set_code: set.set_code,
    set_name: set.set_name ?? undefined,
    is_active: true,
    items: set.components.map((c) => {
      const perSet = Number(c.per_set ?? 0)
      return perSet >= 0.95
        ? { product_code: c.product_code, quantity: Math.max(1, Math.round(perSet)) }
        : { product_code: c.product_code, choice_group: 'ตัวเลือก', quantity: 1 }
    }),
  }
}

function fromSetMenu(set: SetMenu): FormValues {
  return {
    set_code: set.set_code,
    set_name: set.set_name ?? undefined,
    note: set.note ?? undefined,
    is_active: set.is_active,
    items: set.items.map((i) => ({
      product_code: i.product_code, choice_group: i.choice_group ?? undefined, quantity: Number(i.quantity),
    })),
  }
}

function SetLines({ lines }: { lines: SetMenuLine[] }) {
  const fixed = lines.filter((l) => !l.choice_group)
  const groups = new Map<string, SetMenuLine[]>()
  lines.filter((l) => l.choice_group).forEach((l) => groups.set(l.choice_group!, [...(groups.get(l.choice_group!) ?? []), l]))
  const text = (l: SetMenuLine) => (
    <span key={l.product_code}>
      {l.product_code} {l.product_name ?? ''}{Number(l.quantity) !== 1 && ` ×${formatQuantity(l.quantity)}`}
      {' '}{l.unit_cost == null ? <Tag color="orange">ไม่มีต้นทุน</Tag>
        : <Typography.Text type="secondary">({formatMoney(l.unit_cost)})</Typography.Text>}
      {l.extra_price != null && <Tag color="gold" style={{ marginLeft: 4 }}>+{formatMoney(l.extra_price)}</Tag>}
    </span>
  )
  return (
    <Space orientation="vertical" size={2}>
      {fixed.map(text)}
      {[...groups].map(([group, options]) => (
        <span key={group}><Tag color="blue">เลือก 1 · {group}</Tag>
          <Space orientation="vertical" size={0} style={{ paddingLeft: 12 }}>{options.map(text)}</Space>
        </span>
      ))}
    </Space>
  )
}

function SetMenuModal({ editing, codeOptions, onClose }: {
  editing: Editing; codeOptions: CodeOption[]; onClose: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const save = useSaveSetMenu()
  const submit = (values: FormValues) => save.mutate({
    code: values.set_code.trim(),
    input: {
      set_name: values.set_name?.trim() || null,
      note: values.note?.trim() || null,
      is_active: values.is_active,
      items: values.items.map((i) => ({
        product_code: i.product_code.trim(), choice_group: i.choice_group?.trim() || null, quantity: i.quantity,
      })),
    },
  }, {
    onSuccess: () => {
      message.success('บันทึก Set Menu แล้ว')
      onClose()
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  return (
    <Modal open width={760} title={editing.code ? `แก้ไข Set ${editing.code}` : 'กำหนด Set Menu'} okText="บันทึก"
      cancelText="ยกเลิก" confirmLoading={save.isPending} destroyOnHidden onCancel={onClose}
      onOk={() => void form.validateFields().then(submit)}>
      <Form<FormValues> form={form} layout="vertical" initialValues={editing.values}>
        <Space wrap align="start">
          <Form.Item name="set_code" label="รหัส Set (รหัสสินค้าใน POS)" rules={[{ required: true, whitespace: true }]}>
            <Input disabled={!!editing.code} style={{ width: 200 }} />
          </Form.Item>
          <Form.Item name="set_name" label="ชื่อ Set"><Input style={{ width: 300 }} /></Form.Item>
          <Form.Item name="is_active" label="ใช้งาน" valuePropName="checked"><Switch /></Form.Item>
        </Space>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
          ส่วนประกอบที่ "กลุ่มตัวเลือก" ว่าง = ได้ทุกครั้ง · ส่วนประกอบที่กลุ่มเดียวกัน = ลูกค้าเลือก 1 อย่าง
          (ต้นทุนมาตรฐานใช้ค่าเฉลี่ยของตัวเลือก) · ตัวเลือกที่ลูกค้าจ่ายเพิ่ม (ดูจากราคา ** ในบิล) ไม่รวมในค่าเฉลี่ย
          และแสดงแยก ส่วนกลุ่มที่ทุกตัวเลือกมีราคา ราคาเฉลี่ยจะรวมเป็นราคาขายของ Set
        </Typography.Paragraph>
        <Form.List name="items" rules={[{
          validator: async (_, items?: unknown[]) => {
            if (!items?.length) throw new Error('ต้องมีส่วนประกอบอย่างน้อย 1 รายการ')
          },
        }]}>
          {(fields, { add, remove }, { errors }) => (
            <>
              {fields.map((field) => (
                <Space key={field.key} align="baseline" wrap>
                  <Form.Item name={[field.name, 'product_code']} rules={[{ required: true, whitespace: true, message: 'ใส่รหัส' }]}>
                    <AutoComplete options={codeOptions} style={{ width: 300 }} placeholder="รหัสสินค้า/สูตร"
                      filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())} />
                  </Form.Item>
                  <Form.Item name={[field.name, 'choice_group']}>
                    <Input placeholder="กลุ่มตัวเลือก (ว่าง = ได้ทุกครั้ง)" style={{ width: 220 }} />
                  </Form.Item>
                  <Form.Item name={[field.name, 'quantity']} rules={[{ required: true, message: 'ใส่จำนวน' }]}>
                    <InputNumber min={0.001} step={1} style={{ width: 90 }} />
                  </Form.Item>
                  <MinusCircleOutlined onClick={() => remove(field.name)} />
                </Space>
              ))}
              <Button type="dashed" icon={<PlusOutlined />} onClick={() => add({ quantity: 1 })}>เพิ่มส่วนประกอบ</Button>
              <Form.ErrorList errors={errors} />
            </>
          )}
        </Form.List>
        <Form.Item name="note" label="หมายเหตุ" style={{ marginTop: 16 }}><Input.TextArea rows={2} /></Form.Item>
      </Form>
    </Modal>
  )
}

export function SetMenuPage() {
  const { message } = App.useApp()
  const canEdit = usePermission('recipes.edit')
  const isAdmin = useUser()?.admin ?? false
  const hasBranch = useRecipeScopes().includes('BRANCH')
  const [month, setMonth] = useState<dayjs.Dayjs | null>(null)
  const [editing, setEditing] = useState<Editing | null>(null)
  const sets = useSetMenus()
  const detected = useDetectedSetMenus(month)
  const notSets = useNotSets()
  const remove = useDeleteSetMenu()
  const markNotSet = useMarkNotSet()
  const unmarkNotSet = useUnmarkNotSet()
  const unmark = (code: string) => unmarkNotSet.mutateAsync(code).then(
    () => message.success('คืนเป็น Set แล้ว'), (error) => message.error(errorMessage(error)))
  const defined = useMemo(() => new Map((sets.data?.items ?? []).map((s) => [s.set_code, s])), [sets.data])
  const codeOptions = useMemo(() => {
    const options = new Map<string, string>()
    for (const set of detected.data?.items ?? []) {
      for (const c of set.components) options.set(c.product_code, `${c.product_code} ${c.product_name ?? ''}`)
    }
    return [...options].map(([value, label]) => ({ value, label }))
  }, [detected.data])
  const shownMonth = month ?? (detected.data ? dayjs(new Date(detected.data.year, detected.data.month - 1, 1)) : null)

  if (!hasBranch) return <Alert type="warning" showIcon title="บัญชีนี้ยังไม่ได้รับสิทธิ์ข้อมูลสาขา" />

  return (
    <>
      <section className="page-heading"><div className="eyebrow">SET MENU</div><h1>Set Menu โปรโมชั่น</h1>
        <p>กำหนดส่วนประกอบของ Set เพื่อคิดต้นทุนในหน้า Food Cost · ในบิล POS ส่วนประกอบของ Set คือรายการที่ชื่อลงท้ายด้วย **
          ซึ่งจะไม่ถูกนับเป็นยอดขายของเมนูปกติ · ราคาของรายการ ** (เช่น +250) ถูกนับเป็นราคาขายของ Set
          โดยต้นทุนมาตรฐาน/ตัวเลือกเพิ่มเงินอ้างอิงราคาในบิลเดือน {sets.data?.price_month
            ? `${sets.data.price_month.month}/${sets.data.price_month.year}` : 'ล่าสุด'}</p></section>
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        <Card title="Set Menu ที่กำหนดแล้ว" extra={canEdit && (
          <Button type="primary" icon={<PlusOutlined />}
            onClick={() => setEditing({ values: { set_code: '', is_active: true, items: [{ product_code: '', quantity: 1 }] } })}>
            เพิ่ม Set
          </Button>)}>
          <ErrorAlert error={sets.error} />
          <Table<SetMenu> rowKey="set_code" loading={sets.isFetching} dataSource={sets.data?.items ?? []}
            pagination={false} scroll={{ x: 1500 }} locale={{ emptyText: 'ยังไม่มี Set Menu · เลือก "กำหนด Set" จากรายการที่พบในบิลด้านล่าง' }}
            columns={[
              { title: 'รหัส Set', dataIndex: 'set_code', width: 110 },
              { title: 'ชื่อ', render: (_, row) => (
                <Space size={4} wrap>{row.product_name ?? row.set_name ?? '-'}{!row.is_active && <Tag>ปิดใช้งาน</Tag>}
                  {row.note && <Tooltip title={row.note}><Tag>หมายเหตุ</Tag></Tooltip>}</Space>) },
              { title: 'ส่วนประกอบ', render: (_, row) => <SetLines lines={row.items} /> },
              { title: 'ต้นทุนมาตรฐาน', align: 'right', width: 150, render: (_, row) => row.standard_cost != null
                ? formatMoney(row.standard_cost)
                : <Tooltip title={`ยังไม่มีต้นทุนสูตร: ${row.missing_components.join(', ')}`}>
                  <Tag color="orange">ขาดต้นทุน {row.missing_components.length} รายการ</Tag></Tooltip> },
              { title: 'ราคาขาย Set', align: 'right', width: 130, render: (_, row) => row.standard_price == null ? '-'
                : Number(row.standard_extra_price) ? (
                  <Tooltip title={`ราคา ${formatMoney(row.price_eat_in)} + ตัวเลือกที่มีราคาทุกครั้ง ${formatMoney(row.standard_extra_price)}`}>
                    {formatMoney(row.standard_price)}</Tooltip>) : formatMoney(row.standard_price) },
              { title: 'Food Cost %', align: 'right', width: 110, render: (_, row) => row.food_cost_percent == null
                ? '-' : `${formatMoney(row.food_cost_percent)}%` },
              { title: 'ตัวเลือกเพิ่มเงิน', width: 260, render: (_, row) => row.upcharge_options.length ? (
                <Space orientation="vertical" size={0}>{row.upcharge_options.map((o) => (
                  <span key={`${o.choice_group}-${o.product_code}`}>
                    {o.product_code} {o.product_name ?? ''} <Tag color="gold">+{formatMoney(o.extra_price)}</Tag>
                    <Typography.Text type="secondary">
                      ต้นทุน {o.unit_cost == null ? '-' : formatMoney(o.unit_cost)}
                      {o.food_cost_percent != null && ` (${formatMoney(o.food_cost_percent)}%)`}
                    </Typography.Text>
                  </span>))}</Space>) : '-' },
              { title: 'แก้ไขล่าสุด', width: 170, render: (_, row) => (
                <Space orientation="vertical" size={0}>{formatDateTime(row.updated_at)}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>{row.updated_by}</Typography.Text></Space>) },
              ...(canEdit ? [{ title: '', width: 100, render: (_: unknown, row: SetMenu) => (
                <Space>
                  <Button size="small" icon={<EditOutlined />} onClick={() => setEditing({ code: row.set_code, values: fromSetMenu(row) })} />
                  <Popconfirm title={`ลบ Set ${row.set_code}?`} okText="ลบ" cancelText="ยกเลิก"
                    onConfirm={() => remove.mutateAsync(row.set_code).then(
                      () => message.success('ลบแล้ว'), (error) => message.error(errorMessage(error)))}>
                    <Button size="small" danger icon={<DeleteOutlined />} />
                  </Popconfirm>
                </Space>) }] : []),
            ]} />
        </Card>
        <Card title="Set ที่พบในบิล" extra={
          <DatePicker picker="month" format="MM/YYYY" allowClear={false} value={shownMonth} onChange={setMonth} />}>
          <Typography.Paragraph type="secondary">
            รายการที่มีส่วนประกอบ ** ตามหลังในบิลเดียวกัน พร้อมส่วนประกอบที่ลูกค้าได้รับจริง (เฉลี่ยต่อ Set)
          </Typography.Paragraph>
          <ErrorAlert error={detected.error} />
          <Table<DetectedSet> rowKey="set_code" loading={detected.isFetching} dataSource={detected.data?.items ?? []}
            pagination={{ pageSize: 20, hideOnSinglePage: true }} scroll={{ x: 900 }}
            columns={[
              { title: 'รหัส Set', dataIndex: 'set_code', width: 110 },
              { title: 'ชื่อในบิล', dataIndex: 'set_name' },
              { title: 'จำนวนขาย', dataIndex: 'set_quantity', align: 'right', width: 100, render: formatQuantity },
              { title: 'ส่วนประกอบที่ได้รับ (ต่อ Set)', render: (_, row) => (
                <Space orientation="vertical" size={0}>{row.components.map((c) => (
                  <span key={c.product_code}>
                    {c.product_code} {c.product_name} <Typography.Text type="secondary">×{formatQuantity(c.per_set)}</Typography.Text>
                    {c.extra_price != null && <Tag color="gold" style={{ marginLeft: 4 }}>+{formatMoney(c.extra_price)}</Tag>}
                    {c.unit_cost == null && <Tag color="orange" style={{ marginLeft: 4 }}>ไม่มีต้นทุน</Tag>}
                  </span>))}</Space>) },
              { title: 'สถานะ', width: 120, render: (_, row) => row.defined
                ? <Tag color="green">กำหนดแล้ว</Tag> : row.not_set ? <Tag>ไม่ใช่ Set</Tag> : <Tag color="gold">ยังไม่กำหนด</Tag> },
              ...(canEdit || isAdmin ? [{ title: '', width: 200, render: (_: unknown, row: DetectedSet) => {
                const existing = defined.get(row.set_code)
                if (row.not_set) {
                  return isAdmin && (
                    <Popconfirm title={`คืน ${row.set_code} เป็น Set ที่ตรวจพบ?`} okText="คืนเป็น Set" cancelText="ยกเลิก"
                      onConfirm={() => unmark(row.set_code)}>
                      <Button size="small">คืนเป็น Set</Button>
                    </Popconfirm>)
                }
                return (
                  <Space>
                    {canEdit && (
                      <Button size="small" type={existing ? 'default' : 'primary'} onClick={() => setEditing(existing
                        ? { code: existing.set_code, values: fromSetMenu(existing) } : { values: fromDetected(row) })}>
                        {existing ? 'แก้ไข' : 'กำหนด Set'}
                      </Button>)}
                    {isAdmin && !existing && (
                      <Popconfirm title={`ระบุว่า ${row.set_code} ไม่ใช่ Set Menu?`}
                        description="รายงาน Food Cost จะแสดงรหัสนี้เป็นเมนูปกติ" okText="ไม่ใช่ Set" cancelText="ยกเลิก"
                        onConfirm={() => markNotSet.mutateAsync({ code: row.set_code, name: row.set_name }).then(
                          () => message.success('ระบุว่าไม่ใช่ Set แล้ว'), (error) => message.error(errorMessage(error)))}>
                        <Button size="small" danger>ไม่ใช่ Set</Button>
                      </Popconfirm>)}
                  </Space>)
              } }] : []),
            ]} />
        </Card>
        {(notSets.data?.items.length ?? 0) > 0 && (
          <Card title="รายการที่ระบุว่าไม่ใช่ Set">
            <Typography.Paragraph type="secondary">
              ไม่นับเป็น Set ในหน้า Food Cost ทุกสาขาและทุกเดือน (แสดงเป็นเมนูปกติ)
            </Typography.Paragraph>
            <ErrorAlert error={notSets.error} />
            <Table<NotSet> rowKey="product_code" size="small" loading={notSets.isFetching}
              dataSource={notSets.data?.items ?? []} pagination={false}
              columns={[
                { title: 'รหัส', dataIndex: 'product_code', width: 110 },
                { title: 'ชื่อ', dataIndex: 'product_name', render: (name) => name ?? '-' },
                { title: 'ระบุโดย', width: 170, render: (_, row) => (
                  <Space orientation="vertical" size={0}>{formatDateTime(row.updated_at)}
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{row.updated_by}</Typography.Text></Space>) },
                ...(isAdmin ? [{ title: '', width: 130, render: (_: unknown, row: NotSet) => (
                  <Popconfirm title={`คืน ${row.product_code} เป็น Set ที่ตรวจพบ?`} okText="คืนเป็น Set" cancelText="ยกเลิก"
                    onConfirm={() => unmark(row.product_code)}>
                    <Button size="small">คืนเป็น Set</Button>
                  </Popconfirm>) }] : []),
              ]} />
          </Card>)}
      </Space>
      {editing && <SetMenuModal editing={editing} codeOptions={codeOptions} onClose={() => setEditing(null)} />}
    </>
  )
}
