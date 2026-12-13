import { DeleteOutlined, DownloadOutlined, EditOutlined, PlusOutlined, UploadOutlined } from '@ant-design/icons'
import { Alert, App, AutoComplete, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag, Typography, Upload } from 'antd'
import { useMemo, useState } from 'react'
import { usePermission } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { useDebouncedValue } from '../../lib/useDebouncedValue'
import { useIngredientSearch } from '../ingredients/api'
import { type DisplayName, type DisplayNameImportResult, useDeleteDisplayName, useDisplayNames, useSaveDisplayNames,
  useDisplayNameImport, useDisplayNameTemplate } from './api'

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
  const [importOpen, setImportOpen] = useState(false)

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
            <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>นำเข้า Excel</Button>
          )}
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
      {importOpen && <DisplayNameImportModal onClose={() => setImportOpen(false)} />}
    </Card>
  )
}

function DisplayNameImportModal({ onClose }: { onClose: () => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<DisplayNameImportResult | null>(null)
  const preview = useDisplayNameImport(false)
  const commit = useDisplayNameImport(true)
  const template = useDisplayNameTemplate()
  const busy = preview.isPending || commit.isPending
  const check = (selected: File) => {
    setFile(selected)
    setResult(null)
    commit.reset()
    preview.mutate(selected, { onSuccess: setResult })
  }

  return (
    <Modal open title="นำเข้าชื่อใน PDF จาก Excel" width={900} onCancel={onClose}
      closable={!busy} maskClosable={!busy}
      footer={<Space>
        <Button disabled={busy} onClick={onClose}>ปิด</Button>
        {result && !result.committed && (
          <Popconfirm title={`บันทึกชื่อใน PDF ${result.valid} รหัส?`}
            description="รหัสที่มีอยู่จะถูกอัปเดตเป็นชื่อในไฟล์ รหัสอื่นจะไม่เปลี่ยน"
            disabled={busy || result.invalid > 0 || result.valid === 0}
            onConfirm={() => file && commit.mutate(file, { onSuccess: setResult })}
            okText="ยืนยัน" cancelText="ยกเลิก">
            <Button type="primary" loading={commit.isPending}
              disabled={busy || result.invalid > 0 || result.valid === 0}>ยืนยันนำเข้า</Button>
          </Popconfirm>
        )}
      </Space>}>
      <Alert type="info" showIcon style={{ marginBottom: 16 }}
        title="Sheet: display_names — คอลัมน์ material_code และ display_name"
        description="หนึ่งแถวต่อรหัสวัตถุดิบ หลายรหัสใช้ชื่อเดียวกันได้ ตั้งรหัสเป็น Text เพื่อรักษาเลขศูนย์นำหน้า ระบบตรวจข้อมูลก่อนบันทึก และต้องแก้ข้อผิดพลาดทั้งหมดก่อนยืนยัน ไม่มีผลต่อต้นทุน" />
      <Space wrap style={{ marginBottom: 16 }}>
        <Button icon={<DownloadOutlined />} loading={template.isPending} onClick={() => template.mutate()}>
          ดาวน์โหลด Template
        </Button>
        <Upload accept=".xlsx" maxCount={1} showUploadList={false} disabled={busy}
          beforeUpload={(selected) => { check(selected); return false }}>
          <Button icon={<UploadOutlined />} loading={preview.isPending}>เลือกไฟล์ Excel</Button>
        </Upload>
        {file && <Typography.Text>{file.name}</Typography.Text>}
      </Space>
      <ErrorAlert error={preview.error ?? commit.error ?? template.error} />
      {result && <>
        <Space style={{ marginBottom: 12 }}>
          <Tag>ทั้งหมด {result.total}</Tag>
          <Tag color="green">{result.committed ? 'บันทึกแล้ว' : 'พร้อมนำเข้า'} {result.valid}</Tag>
          {result.invalid > 0 && <Tag color="red">ข้อผิดพลาด {result.invalid}</Tag>}
        </Space>
        <Table rowKey="row" size="small" dataSource={result.items}
          pagination={{ pageSize: 20, hideOnSinglePage: true }} scroll={{ x: 750 }}
          columns={[
            { title: 'แถว', dataIndex: 'row', width: 60 },
            { title: 'รหัสวัตถุดิบ', dataIndex: 'material_code' },
            { title: 'ชื่อในระบบ', dataIndex: 'material_name' },
            { title: 'ชื่อใน PDF เดิม', dataIndex: 'previous_name' },
            { title: 'ชื่อใน PDF ใหม่', dataIndex: 'display_name' },
            { title: 'ผลตรวจ', dataIndex: 'errors', render: (errors: string[]) =>
              errors.length ? <Typography.Text type="danger">{errors.join(' · ')}</Typography.Text>
                : <Tag color="green">{result.committed ? 'บันทึกแล้ว' : 'พร้อม'}</Tag> },
          ]} />
      </>}
    </Modal>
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
