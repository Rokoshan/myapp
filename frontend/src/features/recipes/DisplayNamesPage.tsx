import { DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons'
import { App, AutoComplete, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag, Typography } from 'antd'
import { useMemo, useState } from 'react'
import { usePermission } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { useDebouncedValue } from '../../lib/useDebouncedValue'
import { useIngredientSearch } from '../ingredients/api'
import { type DisplayName, useDeleteDisplayName, useDisplayNames, useSaveDisplayNames } from './api'

interface Group {
  display_name: string
  items: DisplayName[]
}

export function DisplayNamesPage() {
  const canEdit = usePermission('recipes.edit')
  const { data = [], isLoading, error } = useDisplayNames()
  const remove = useDeleteDisplayName()
  const { message } = App.useApp()
  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState<Group | null>(null)

  const groups = useMemo(() => {
    const map = new Map<string, DisplayName[]>()
    for (const row of data) map.set(row.display_name, [...(map.get(row.display_name) ?? []), row])
    const q = search.trim().toLowerCase()
    return [...map.entries()]
      .map(([display_name, items]) => ({ display_name, items }))
      .filter(
        (g) =>
          !q ||
          g.display_name.toLowerCase().includes(q) ||
          g.items.some((i) => i.material_code.toLowerCase().includes(q) || (i.material_name ?? '').toLowerCase().includes(q)),
      )
      .sort((a, b) => a.display_name.localeCompare(b.display_name, 'th'))
  }, [data, search])

  const deleteCode = async (code: string) => {
    try {
      await remove.mutateAsync(code)
      message.success(`ลบ ${code} แล้ว`)
    } catch (err) {
      message.error(errorMessage(err))
    }
  }

  return (
    <Card
      title="ชื่อวัตถุดิบที่แสดงใน PDF"
      extra={
        <Space wrap>
          <Input.Search allowClear placeholder="ค้นหาชื่อ / รหัส" style={{ width: 240 }} onSearch={setSearch} onChange={(e) => !e.target.value && setSearch('')} />
          {canEdit && (
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setEditing({ display_name: '', items: [] })}>
              เพิ่มชื่อ
            </Button>
          )}
        </Space>
      }
    >
      <Typography.Paragraph type="secondary">
        จับคู่วัตถุดิบหลายรหัส (เช่น น้ำปลาต่างยี่ห้อ) ให้ใช้ชื่อเดียวกันใน PDF สูตรอาหาร — ช่องรหัสใน PDF ยังเป็นรหัสจริง
        และไม่มีผลต่อการคำนวณต้นทุน รหัสที่ไม่ได้จับคู่จะใช้ชื่อเดิมจากระบบ
      </Typography.Paragraph>
      {error && <ErrorAlert error={error} />}
      <Table<Group>
        rowKey="display_name"
        size="small"
        loading={isLoading}
        dataSource={groups}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
        columns={[
          {
            title: 'ชื่อใน PDF',
            dataIndex: 'display_name',
            width: 240,
            sorter: (a, b) => a.display_name.localeCompare(b.display_name, 'th'),
            render: (name: string) => <Typography.Text strong>{name}</Typography.Text>,
          },
          {
            title: 'วัตถุดิบในระบบ',
            render: (_, group) => (
              <Space orientation="vertical" size={2}>
                {group.items.map((item) => (
                  <Space key={item.material_code} size={4}>
                    <Tag>{item.material_code}</Tag>
                    <span>{item.material_name ?? <Typography.Text type="danger">ไม่พบในระบบ</Typography.Text>}</span>
                    {canEdit && (
                      <Popconfirm title={`ลบการจับคู่ ${item.material_code}?`} onConfirm={() => deleteCode(item.material_code)}>
                        <Button size="small" type="text" danger icon={<DeleteOutlined />} />
                      </Popconfirm>
                    )}
                  </Space>
                ))}
              </Space>
            ),
          },
          {
            title: 'จำนวน',
            width: 90,
            align: 'right',
            sorter: (a, b) => a.items.length - b.items.length,
            render: (_, group) => group.items.length,
          },
          ...(canEdit
            ? [
                {
                  title: '',
                  width: 80,
                  render: (_: unknown, group: Group) => (
                    <Button size="small" icon={<EditOutlined />} onClick={() => setEditing(group)}>
                      แก้ไข
                    </Button>
                  ),
                },
              ]
            : []),
        ]}
      />
      {editing && (
        <DisplayNameModal
          group={editing}
          names={groups.map((g) => g.display_name)}
          onClose={() => setEditing(null)}
        />
      )}
    </Card>
  )
}

function DisplayNameModal({ group, names, onClose }: { group: Group; names: string[]; onClose: () => void }) {
  const { message } = App.useApp()
  const save = useSaveDisplayNames()
  const remove = useDeleteDisplayName()
  const [name, setName] = useState(group.display_name)
  const [codes, setCodes] = useState(group.items.map((i) => i.material_code))
  const [labels, setLabels] = useState<Record<string, string>>(
    Object.fromEntries(group.items.map((i) => [i.material_code, `${i.material_code} - ${i.material_name ?? ''}`])),
  )
  const [search, setSearch] = useState('')
  const q = useDebouncedValue(search, 300)
  const { data: found = [], isFetching } = useIngredientSearch(q)

  const options = [
    ...codes.filter((c) => !found.some((f) => f.code === c)).map((c) => ({ value: c, label: labels[c] ?? c })),
    ...found.map((f) => ({ value: f.code, label: `${f.code} - ${f.name}` })),
  ]

  const submit = async () => {
    const displayName = name.trim()
    if (!displayName || codes.length === 0) {
      message.warning('กรุณาใส่ชื่อและเลือกวัตถุดิบอย่างน้อย 1 รายการ')
      return
    }
    try {
      await save.mutateAsync({ display_name: displayName, material_codes: codes })
      // Codes taken out of this group fall back to their original names.
      for (const item of group.items) if (!codes.includes(item.material_code)) await remove.mutateAsync(item.material_code)
      message.success('บันทึกแล้ว')
      onClose()
    } catch (err) {
      message.error(errorMessage(err))
    }
  }

  return (
    <Modal
      open
      title={group.display_name ? `แก้ไข "${group.display_name}"` : 'เพิ่มชื่อใน PDF'}
      okText="บันทึก"
      cancelText="ยกเลิก"
      confirmLoading={save.isPending || remove.isPending}
      onOk={submit}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form layout="vertical" component="div">
        <Form.Item label="ชื่อที่แสดงใน PDF" required>
          <AutoComplete
            value={name}
            maxLength={255}
            placeholder="เช่น น้ำปลา"
            options={names.filter((n) => n !== group.display_name).map((value) => ({ value }))}
            filterOption={(input, option) => String(option?.value ?? '').includes(input)}
            onChange={setName}
          />
        </Form.Item>
        <Form.Item label="วัตถุดิบในระบบ" required extra="รหัสที่เคยจับคู่กับชื่ออื่นจะถูกย้ายมาที่ชื่อนี้">
          <Select
            mode="multiple"
            value={codes}
            options={options}
            loading={isFetching}
            placeholder="ค้นหารหัสหรือชื่อวัตถุดิบ"
            showSearch={{ filterOption: false, onSearch: setSearch }}
            notFoundContent={q ? (isFetching ? 'กำลังค้นหา...' : 'ไม่พบวัตถุดิบ') : 'พิมพ์เพื่อค้นหา'}
            onChange={(next: string[], selected) => {
              const picked = (Array.isArray(selected) ? selected : [selected]).filter((o) => o !== undefined)
              setLabels((prev) => ({
                ...prev,
                ...Object.fromEntries(picked.map((o) => [String(o.value), String(o.label)])),
              }))
              setCodes(next)
            }}
          />
        </Form.Item>
      </Form>
    </Modal>
  )
}
