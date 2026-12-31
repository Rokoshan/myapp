import { DeleteOutlined, EditOutlined, RollbackOutlined, SaveOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, App, Button, Card, Checkbox, Collapse, DatePicker, Descriptions, Drawer, Flex, Input, InputNumber,
  Popconfirm, Select, Space, Table, Tag, Typography,
} from 'antd'
import dayjs from 'dayjs'
import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDate, formatDateTime, formatMoney } from '../../lib/format'

const PATH = '/api/v1/document-edits'

interface DocumentRow {
  document_no: string
  document_date: string
  document_type: string
  branch: string
  from_branch: string | null
  invoice_ref: string | null
  document_ref: string | null
  line_count: number
  amount: string | null
  locked: number | boolean
  reason: string | null
  updated_by: string | null
}
interface LineRow {
  line_no: number
  document_date: string
  document_type: string
  material_code: string
  material_name: string
  material_unit: string
  qty: string
  material_cost: string
  from_branch: string | null
  branch: string
  invoice_ref: string | null
}
interface Override {
  original: LineRow[] | null
  reason: string | null
  updated_by: string | null
  updated_at: string
}
interface HistoryRow {
  id: number
  action: 'edit' | 'undo'
  reason: string | null
  before: LineRow[]
  after: LineRow[]
  edited_by: string | null
  edited_at: string
}
interface Detail {
  lines: LineRow[]
  override: Override | null
  history: HistoryRow[]
}
interface Material {
  material_code: string
  material_name: string
  material_unit: string
}
interface Draft {
  key: string
  line_no: number | null
  material_code: string
  material_name: string
  material_unit: string
  qty: number | null
  material_cost: number | null
  original?: { qty: number; material_cost: number; material_unit: string }
}
interface UnitOption {
  unit: string
  code: string
  factor: string
  unit_price: string | null
}
interface Change {
  key: string
  label: string
  detail: string
  unsaved?: boolean
}
type Line = Pick<LineRow, 'material_code' | 'material_name' | 'material_unit'> & {
  qty: number | string | null
  material_cost: number | string | null
}
interface Head { document_date: string; branch: string }

let nextKey = 1
const money = (value: number) => formatMoney(value.toFixed(2))
const quantity = (value: number | string | null) =>
  Number(value ?? 0).toLocaleString('th-TH', { maximumFractionDigits: 3 })
const amountOf = (rows: { qty: number | string | null; material_cost: number | string | null }[]) =>
  rows.reduce((sum, row) => sum + Number(row.qty ?? 0) * Number(row.material_cost ?? 0), 0)
const toDraft = (line: LineRow): Draft => ({
  key: `l${line.line_no}`, line_no: line.line_no, material_code: line.material_code, material_name: line.material_name,
  material_unit: line.material_unit, qty: Number(line.qty), material_cost: Number(line.material_cost),
  original: { qty: Number(line.qty), material_cost: Number(line.material_cost), material_unit: line.material_unit },
})
const findUnit = (units: UnitOption[] | undefined, unit: string) =>
  units?.find((u) => u.unit === unit || u.code === unit)

// Lines are paired by material code in document order; unpaired lines are additions or deletions.
function diffDocument(baseHead: Head, base: Line[], head: Head, lines: Line[]): Change[] {
  const changes: Change[] = []
  if (baseHead.document_date !== head.document_date) changes.push({ key: `date|${head.document_date}`,
    label: 'วันที่เอกสาร', detail: `${formatDate(baseHead.document_date)} → ${formatDate(head.document_date)}` })
  if (baseHead.branch !== head.branch) changes.push({ key: `branch|${head.branch}`,
    label: 'สาขา', detail: `${baseHead.branch} → ${head.branch}` })
  const group = (rows: Line[]) => rows.reduce((map, row) => {
    map.set(row.material_code, [...(map.get(row.material_code) ?? []), row])
    return map
  }, new Map<string, Line[]>())
  const before = group(base)
  const after = group(lines)
  for (const code of new Set([...before.keys(), ...after.keys()])) {
    const olds = before.get(code) ?? []
    const news = after.get(code) ?? []
    for (let i = 0; i < Math.max(olds.length, news.length); i++) {
      const oldRow = olds[i]
      const newRow = news[i]
      const label = `${code} · ${(newRow ?? oldRow).material_name}`
      if (!oldRow) {
        changes.push({ key: `add|${code}|${i}|${newRow.material_unit}|${newRow.qty}|${newRow.material_cost}`, label,
          detail: `เพิ่มบรรทัด ${quantity(newRow.qty)} ${newRow.material_unit} × ${money(Number(newRow.material_cost ?? 0))}` })
        continue
      }
      if (!newRow) {
        changes.push({ key: `delete|${code}|${i}`, label,
          detail: `ลบบรรทัด (เดิม ${quantity(oldRow.qty)} ${oldRow.material_unit} × ${money(Number(oldRow.material_cost))})` })
        continue
      }
      const parts: string[] = []
      if (oldRow.material_unit !== newRow.material_unit) parts.push(`หน่วย ${oldRow.material_unit} → ${newRow.material_unit}`)
      if (Number(oldRow.qty) !== Number(newRow.qty)) parts.push(`จำนวน ${quantity(oldRow.qty)} → ${quantity(newRow.qty)}`)
      if (Number(oldRow.material_cost) !== Number(newRow.material_cost)) {
        parts.push(`ต้นทุน/หน่วย ${money(Number(oldRow.material_cost))} → ${money(Number(newRow.material_cost ?? 0))}`)
      }
      if (parts.length) changes.push({ key: `edit|${code}|${i}|${parts.join('|')}`, label, detail: parts.join(' · ') })
    }
  }
  const oldTotal = amountOf(base)
  const newTotal = amountOf(lines)
  if (Math.abs(oldTotal - newTotal) >= 0.005) changes.push({ key: `total|${newTotal.toFixed(2)}`,
    label: 'ยอดรวม', detail: `${money(oldTotal)} → ${money(newTotal)} (${newTotal >= oldTotal ? '+' : ''}${money(newTotal - oldTotal)})` })
  return changes
}
// Edited values are highlighted so the admin can see what differs from the loaded document.
const changedStyle = { background: '#fff7e6', borderColor: '#fa8c16' }
const changed = (flag: boolean) => (flag ? changedStyle : undefined)

function MaterialPicker({ onPick }: { onPick: (material: Material) => void }) {
  const [search, setSearch] = useState('')
  const [term, setTerm] = useState('')
  useEffect(() => {
    const timer = setTimeout(() => setTerm(search.trim()), 300)
    return () => clearTimeout(timer)
  }, [search])
  const query = useQuery({
    queryKey: ['document-edit-materials', term],
    queryFn: () => api.get<{ items: Material[] }>(`${PATH}/materials`, { q: term }),
    enabled: term.length > 0,
  })
  const items = query.data?.items ?? []
  return (
    <Select showSearch value={null} placeholder="+ เพิ่มบรรทัด: ค้นหารหัสหรือชื่อวัตถุดิบ" style={{ width: 420 }}
      filterOption={false} searchValue={search} onSearch={setSearch} loading={query.isFetching}
      aria-label="เพิ่มวัตถุดิบ" notFoundContent={term ? 'ไม่พบวัตถุดิบ' : 'พิมพ์เพื่อค้นหา'}
      options={items.map((m, i) => ({
        value: String(i), label: `${m.material_code} · ${m.material_name} (${m.material_unit})`,
      }))}
      onSelect={(value) => {
        if (value == null) return
        onPick(items[Number(value)])
        setSearch('')
      }} />
  )
}

function DocumentEditor({ documentNo, branches, onClose }: {
  documentNo: string
  branches: string[]
  onClose: () => void
}) {
  const query = useQuery({
    queryKey: ['document-edit', documentNo],
    queryFn: () => api.get<Detail>(`${PATH}/${encodeURIComponent(documentNo)}`),
  })
  return (
    <Drawer open width={1100} title={`แก้ไขเอกสาร ${documentNo}`} onClose={onClose} destroyOnClose>
      {query.error && <ErrorAlert error={query.error} />}
      {query.isLoading && <Typography.Text type="secondary">กำลังโหลด...</Typography.Text>}
      {!!query.data?.lines.length && (
        // Remount after each save/undo so the form starts from the reloaded document.
        <EditorForm key={query.dataUpdatedAt} documentNo={documentNo} detail={query.data} branches={branches} />
      )}
    </Drawer>
  )
}

function EditorForm({ documentNo, detail, branches }: { documentNo: string; detail: Detail; branches: string[] }) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const head = detail.lines[0]
  const [drafts, setDrafts] = useState<Draft[]>(() => detail.lines.map(toDraft))
  const [documentDate, setDocumentDate] = useState(() => dayjs(head.document_date))
  const [branch, setBranch] = useState(head.branch)
  const [reason, setReason] = useState(detail.override?.reason ?? '')
  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ['document-edit', documentNo] })
    await queryClient.invalidateQueries({ queryKey: ['document-edits'] })
  }
  const save = useMutation({
    mutationFn: () => api.put(`${PATH}/${encodeURIComponent(documentNo)}`, {
      document_date: documentDate?.format('YYYY-MM-DD'), branch, reason: reason.trim() || null,
      lines: drafts.map((row) => ({
        line_no: row.line_no, qty: row.qty, material_cost: row.material_cost, material_unit: row.material_unit,
        ...(row.line_no == null ? { material_code: row.material_code, material_name: row.material_name } : {}),
      })),
    }),
    onSuccess: async () => {
      message.success('บันทึกและล็อกเอกสารแล้ว · การดึงข้อมูลจาก POS จะไม่ทับเอกสารนี้')
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const undo = useMutation({
    mutationFn: () => api.delete(`${PATH}/${encodeURIComponent(documentNo)}`),
    onSuccess: async () => {
      message.success('คืนค่าจาก POS และปลดล็อกแล้ว')
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })

  const setDraft = (key: string, change: Partial<Draft>) =>
    setDrafts((rows) => rows.map((row) => (row.key === key ? { ...row, ...change } : row)))
  const loaded = detail.lines
  const incomplete = drafts.some((row) => row.qty == null || row.material_cost == null)
  const dateChanged = documentDate.format('YYYY-MM-DD') !== head.document_date
  const branchChanged = branch !== head.branch
  const linesChanged = drafts.length !== loaded.length || drafts.some((row) => row.line_no == null
    || row.qty !== row.original?.qty || row.material_cost !== row.original?.material_cost
    || row.material_unit !== row.original?.material_unit)
  const reasonChanged = reason.trim() !== (detail.override?.reason ?? '')
  const dirty = dateChanged || branchChanged || linesChanged || (!!detail.override && reasonChanged)
  const branchOptions = useMemo(() => branches.map((b) => ({ value: b, label: b })), [branches])

  const codes = useMemo(() => [...new Set(drafts.map((row) => row.material_code))].sort().join(','), [drafts])
  const documentDay = documentDate.format('YYYY-MM-DD')
  const unitsQuery = useQuery({
    queryKey: ['document-edit-units', codes, documentDay],
    queryFn: () => api.get<{ items: Record<string, UnitOption[]> }>(`${PATH}/units`,
      { codes, document_date: documentDay }),
    enabled: codes.length > 0,
    staleTime: 5 * 60_000,
    placeholderData: (previous) => previous,
  })
  const units = unitsQuery.data?.items ?? {}
  const changeUnit = (row: Draft, unit: string) => {
    const options = units[row.material_code]
    const from = findUnit(options, row.material_unit)
    const to = findUnit(options, unit)
    let cost = row.material_cost
    // Keep the value of the line: the cost scales with the unit size; without a usable cost use the price list.
    if (from && to && cost && Number(from.factor) > 0) {
      const exact = cost / Number(from.factor) * Number(to.factor)
      cost = Math.round(exact * 100) / 100
      if (Math.abs(exact - cost) > 1e-9) {
        message.warning(`ต้นทุนต่อ${unit} คำนวณได้ ${exact.toLocaleString('th-TH', { maximumFractionDigits: 6 })} `
          + `ปัดเป็น ${money(cost)} (ระบบเก็บทศนิยม 2 ตำแหน่ง) · ตรวจยอดรวมอีกครั้ง`)
      }
    } else if (to?.unit_price != null) {
      cost = Number(to.unit_price)
    }
    setDraft(row.key, { material_unit: unit, material_cost: cost })
  }

  const [search, setSearch] = useState('')
  // A sort is a snapshot of the order when the header is clicked, so rows stay put while their amounts are edited.
  const [sortOrder, setSortOrder] = useState<'ascend' | 'descend' | null>(null)
  const [sortedKeys, setSortedKeys] = useState<string[]>([])
  const applySort = (order: 'ascend' | 'descend' | null) => {
    setSortOrder(order)
    const sign = order === 'descend' ? -1 : 1
    setSortedKeys(order ? [...drafts].sort((a, b) =>
      sign * ((a.qty ?? 0) * (a.material_cost ?? 0) - (b.qty ?? 0) * (b.material_cost ?? 0))).map((row) => row.key) : [])
  }
  const visible = useMemo(() => {
    const term = search.trim().toLowerCase()
    const rows = term ? drafts.filter((row) => row.material_code.toLowerCase().includes(term)
      || row.material_name.toLowerCase().includes(term)) : drafts
    if (!sortOrder) return rows
    const rank = new Map(sortedKeys.map((key, i) => [key, i]))
    return [...rows].sort((a, b) => (rank.get(a.key) ?? Infinity) - (rank.get(b.key) ?? Infinity))
  }, [drafts, search, sortOrder, sortedKeys])

  const changes = useMemo(() => {
    const posLines = detail.override?.original?.length ? detail.override.original : loaded
    const posHead = { document_date: posLines[0].document_date, branch: posLines[0].branch }
    const current = { document_date: documentDay, branch }
    const fromPos = diffDocument(posHead, posLines, current, drafts)
    const unsaved = diffDocument({ document_date: head.document_date, branch: head.branch }, loaded, current, drafts)
    const posKeys = new Set(fromPos.map((change) => change.key))
    const unsavedKeys = new Set(unsaved.map((change) => change.key))
    return [
      ...fromPos.map((change) => ({ ...change, unsaved: unsavedKeys.has(change.key) })),
      ...unsaved.filter((change) => !posKeys.has(change.key)).map((change) => ({ ...change, unsaved: true })),
    ]
  }, [detail.override, loaded, head, documentDay, branch, drafts])

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Flex wrap gap="small" justify="space-between" align="center">
        {detail.override
          ? <Alert style={{ flex: 1 }} type="warning" showIcon
              message="เอกสารนี้ถูกแก้ไขและล็อกแล้ว · การดึงข้อมูลจาก POS จะข้ามเอกสารนี้"
              description={`แก้ไขล่าสุดโดย ${detail.override.updated_by ?? '-'} เมื่อ `
                + formatDateTime(detail.override.updated_at)
                + (detail.override.reason ? ` · เหตุผล: ${detail.override.reason}` : '')} />
          : <Alert style={{ flex: 1 }} type="info" showIcon
              message="ข้อมูลจาก POS · เมื่อบันทึกแล้วเอกสารจะถูกล็อก ไม่ถูกทับตอนดึงข้อมูลครั้งถัดไป" />}
        <Space>
          {detail.override && (
            <Popconfirm title="คืนค่าเอกสารนี้เป็นข้อมูลจาก POS ก่อนแก้ไข และปลดล็อก?" okText="คืนค่า"
              cancelText="ยกเลิก" onConfirm={() => undo.mutate()}>
              <Button icon={<RollbackOutlined />} loading={undo.isPending}>ยกเลิกการแก้ไข</Button>
            </Popconfirm>
          )}
          <Button type="primary" icon={<SaveOutlined />} loading={save.isPending}
            disabled={!dirty || incomplete || !drafts.length} onClick={() => save.mutate()}>บันทึก</Button>
        </Space>
      </Flex>
      <Descriptions size="small" column={3} bordered items={[
        { key: 'type', label: 'ประเภทเอกสาร', children: head.document_type },
        { key: 'from', label: 'จากสาขา', children: head.from_branch ?? '-' },
        { key: 'invoice', label: 'เลขที่อ้างอิง', children: head.invoice_ref ?? '-' },
      ]} />
      <Flex wrap gap="middle" align="center">
        <Space>
          <Typography.Text>วันที่เอกสาร</Typography.Text>
          <DatePicker value={documentDate} format="DD/MM/YYYY" allowClear={false} aria-label="วันที่เอกสาร"
            style={changed(dateChanged)} onChange={(value) => value && setDocumentDate(value)} />
          {dateChanged && <Tag color="orange">เดิม: {formatDate(head.document_date)}</Tag>}
        </Space>
        <Space>
          <Typography.Text>สาขา</Typography.Text>
          <Select value={branch} onChange={setBranch} options={branchOptions} style={{ width: 200 }}
            aria-label="สาขา" status={branchChanged ? 'warning' : undefined} />
          {branchChanged && <Tag color="orange">เดิม: {head.branch}</Tag>}
        </Space>
        <Input value={reason} maxLength={500} placeholder="เหตุผลการแก้ไข (ไม่บังคับ)"
          style={{ flex: 1, minWidth: 240 }} aria-label="เหตุผลการแก้ไข" onChange={(e) => setReason(e.target.value)} />
      </Flex>
      <Input.Search allowClear value={search} onChange={(e) => setSearch(e.target.value)}
        placeholder="ค้นหาวัตถุดิบในเอกสารนี้: รหัสหรือชื่อ" aria-label="ค้นหาวัตถุดิบในเอกสาร" style={{ maxWidth: 420 }} />
      <Table<Draft> rowKey="key" size="small" dataSource={visible}
        pagination={{ defaultPageSize: 50, showSizeChanger: true, hideOnSinglePage: true }}
        locale={{ emptyText: search ? 'ไม่พบวัตถุดิบที่ค้นหา' : undefined }}
        onChange={(_, __, sorter) => {
          const order = (Array.isArray(sorter) ? sorter[0]?.order : sorter.order) ?? null
          if (order !== sortOrder) applySort(order)
        }}
        columns={[
          { title: '#', key: 'no', width: 60, render: (_, row) => row.line_no == null
            ? <Tag color="green">ใหม่</Tag> : row.line_no },
          { title: 'รหัส', dataIndex: 'material_code', width: 120 },
          { title: 'วัตถุดิบ', dataIndex: 'material_name' },
          { title: 'หน่วย', key: 'unit', width: 150, render: (_, row) => {
            const options = units[row.material_code] ?? []
            const current = findUnit(options, row.material_unit)
            const unitChanged = !!row.original && row.material_unit !== row.original.material_unit
            return (
              <Space direction="vertical" size={2} style={{ width: '100%' }}>
                <Select size="small" value={current?.unit ?? row.material_unit} aria-label="หน่วย"
                  style={{ width: '100%' }} status={unitChanged ? 'warning' : undefined}
                  loading={unitsQuery.isFetching && !options.length} popupMatchSelectWidth={false}
                  options={[
                    ...(current ? [] : [{ value: row.material_unit, label: row.material_unit }]),
                    ...options.map((u) => ({
                      value: u.unit,
                      label: `${u.unit} (×${quantity(u.factor)}${u.unit_price != null ? ` · ${money(Number(u.unit_price))}` : ''})`,
                    })),
                  ]}
                  labelRender={({ value }) => String(value)}
                  onChange={(unit: string) => changeUnit(row, unit)} />
                {unitChanged && <Tag color="orange" style={{ marginInlineEnd: 0 }}>เดิม: {row.original?.material_unit}</Tag>}
              </Space>
            )
          } },
          { title: 'จำนวน', key: 'qty', width: 140, render: (_, row) => (
            <InputNumber value={row.qty} precision={3} aria-label="จำนวน"
              style={{ width: '100%', ...changed(!!row.original && row.qty !== row.original.qty) }}
              onChange={(value) => setDraft(row.key, { qty: value })} />) },
          { title: 'ต้นทุน/หน่วย', key: 'cost', width: 150, render: (_, row) => (
            <InputNumber value={row.material_cost} min={0} precision={2} aria-label="ต้นทุนต่อหน่วย"
              style={{ width: '100%', ...changed(!!row.original && row.material_cost !== row.original.material_cost) }}
              onChange={(value) => setDraft(row.key, { material_cost: value })} />) },
          { title: 'ยอดรวม', key: 'amount', width: 120, align: 'right', sorter: true, sortOrder,
            render: (_, row) => money((row.qty ?? 0) * (row.material_cost ?? 0)) },
          { title: '', key: 'remove', width: 50, render: (_, row) => (
            <Button type="text" danger icon={<DeleteOutlined />} aria-label="ลบบรรทัด" disabled={drafts.length === 1}
              onClick={() => setDrafts((rows) => rows.filter((r) => r.key !== row.key))} />) },
        ]} />
      <Flex wrap gap="middle" align="center">
        <MaterialPicker onPick={(m) => setDrafts((rows) => [...rows, {
          key: `n${nextKey++}`, line_no: null, ...m, qty: 1, material_cost: 0,
        }])} />
        <Typography.Text>
          {drafts.length} บรรทัด · ยอดรวม <b>{money(amountOf(drafts))}</b> บาท
          {linesChanged && <> (ก่อนแก้ {money(amountOf(loaded))})</>}
        </Typography.Text>
        {incomplete && <Typography.Text type="warning">กรอกจำนวนและต้นทุนให้ครบทุกบรรทัด</Typography.Text>}
      </Flex>
      <Card size="small" title={`สรุปการแก้ไขเทียบกับข้อมูลจาก POS (${changes.length})`}>
        {changes.length ? (
          <Table<Change> rowKey="key" size="small" pagination={false} dataSource={changes} columns={[
            { title: 'รายการ', dataIndex: 'label', width: 320 },
            { title: 'การเปลี่ยนแปลง', dataIndex: 'detail' },
            { title: 'สถานะ', key: 'status', width: 130, render: (_, row) => row.unsaved
              ? <Tag color="orange">ยังไม่บันทึก</Tag> : <Tag color="blue">บันทึกแล้ว</Tag> },
          ]} />
        ) : <Typography.Text type="secondary">ยังไม่มีการแก้ไข · ข้อมูลตรงกับ POS</Typography.Text>}
      </Card>
      {!!detail.history.length && (
        <Collapse size="small" items={[{
          key: 'history', label: `ประวัติการแก้ไข (${detail.history.length})`,
          children: (
            <Table<HistoryRow> rowKey="id" size="small" pagination={false} dataSource={detail.history} columns={[
              { title: 'เมื่อ', dataIndex: 'edited_at', width: 150, render: formatDateTime },
              { title: 'โดย', dataIndex: 'edited_by', width: 120 },
              { title: 'การทำงาน', dataIndex: 'action', width: 130, render: (action: string) => action === 'undo'
                ? <Tag>คืนค่าจาก POS</Tag> : <Tag color="orange">แก้ไข</Tag> },
              { title: 'บรรทัด', key: 'lines', width: 100,
                render: (_, row) => `${row.before.length} → ${row.after.length}` },
              { title: 'ยอดรวม', key: 'amount', width: 230,
                render: (_, row) => `${money(amountOf(row.before))} → ${money(amountOf(row.after))}` },
              { title: 'เหตุผล', dataIndex: 'reason', render: (v: string | null) => v ?? '-' },
            ]} />
          ),
        }]} />
      )}
    </Space>
  )
}

export function DocumentEditsPage() {
  const [month, setMonth] = useState(() => dayjs().startOf('month'))
  const [documentType, setDocumentType] = useState<string>()
  const [branch, setBranch] = useState<string>()
  const [search, setSearch] = useState('')
  const [lockedOnly, setLockedOnly] = useState(false)
  const [opened, setOpened] = useState<string | null>(null)

  const query = useQuery({
    queryKey: ['document-edits', month.year(), month.month() + 1, documentType ?? '', branch ?? '', search, lockedOnly],
    queryFn: () => api.get<{ document_types: string[]; branches: string[]; documents: DocumentRow[] }>(PATH, {
      year: month.year(), month: month.month() + 1, document_type: documentType, branch, q: search.trim(),
      locked_only: lockedOnly || undefined,
    }),
    placeholderData: (previous) => previous,
  })
  const documents = query.data?.documents ?? []
  const branches = query.data?.branches ?? []

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>แก้ไขเอกสาร POS</Typography.Title>
      <Alert type="info" showIcon message="แก้ไขเอกสารที่ดึงมาจาก POS (เฉพาะ Admin)"
        description={'แก้ได้: วันที่เอกสาร สาขา หน่วย จำนวน ต้นทุนต่อหน่วย และเพิ่ม/ลบบรรทัด · เอกสารที่บันทึกแล้วจะถูกล็อก '
          + 'การดึงข้อมูลจาก POS ครั้งถัดไปและการเติมราคาอัตโนมัติจะข้ามเอกสารนี้ · กด "ยกเลิกการแก้ไข" เพื่อคืนค่าจาก POS'} />
      <Card size="small">
        <Flex wrap gap="small" align="center" style={{ marginBottom: 12 }}>
          <DatePicker picker="month" aria-label="เดือน" value={month} format="MM/YYYY" allowClear={false}
            onChange={(value) => value && setMonth(value.startOf('month'))} />
          <Select allowClear placeholder="ทุกประเภทเอกสาร" style={{ width: 220 }} value={documentType}
            onChange={setDocumentType} aria-label="ประเภทเอกสาร"
            options={(query.data?.document_types ?? []).map((t) => ({ value: t, label: t }))} />
          <Select allowClear placeholder="ทุกสาขา" style={{ width: 180 }} value={branch} onChange={setBranch}
            aria-label="สาขา" options={branches.map((b) => ({ value: b, label: b }))} />
          <Input.Search allowClear placeholder="เลขที่เอกสาร / เลขอ้างอิง" style={{ width: 240 }}
            aria-label="ค้นหาเอกสาร" onSearch={setSearch} />
          <Checkbox checked={lockedOnly} onChange={(e) => setLockedOnly(e.target.checked)}>เฉพาะที่แก้ไขแล้ว</Checkbox>
          <Typography.Text type="secondary">{documents.length.toLocaleString()} เอกสาร</Typography.Text>
        </Flex>
        {query.error && <ErrorAlert error={query.error} />}
        <Table<DocumentRow> rowKey="document_no" size="small" loading={query.isFetching} dataSource={documents}
          pagination={{ defaultPageSize: 50, showSizeChanger: true }}
          onRow={(row) => ({ onDoubleClick: () => setOpened(row.document_no) })}
          columns={[
            { title: 'วันที่', dataIndex: 'document_date', width: 105, render: formatDate },
            { title: 'เลขที่เอกสาร', dataIndex: 'document_no', width: 160 },
            { title: 'ประเภท', dataIndex: 'document_type', width: 190 },
            { title: 'สาขา', key: 'branch', render: (_, row) => row.from_branch && row.from_branch !== row.branch
              ? `${row.from_branch} → ${row.branch}` : row.branch },
            { title: 'อ้างอิง', key: 'ref', width: 140, render: (_, row) => row.invoice_ref ?? row.document_ref ?? '-' },
            { title: 'บรรทัด', dataIndex: 'line_count', width: 75, align: 'right' },
            { title: 'ยอดรวม', dataIndex: 'amount', width: 120, align: 'right', render: formatMoney,
              sorter: (a, b) => Number(a.amount ?? 0) - Number(b.amount ?? 0) },
            { title: 'สถานะ', key: 'status', width: 160, render: (_, row) => row.locked
              ? <Tag color="orange" title={row.reason ?? undefined}>แก้ไขแล้ว · {row.updated_by ?? '-'}</Tag>
              : <Tag>POS</Tag> },
            { title: '', key: 'edit', width: 60, render: (_, row) => (
              <Button type="text" icon={<EditOutlined />} aria-label={`แก้ไข ${row.document_no}`}
                onClick={() => setOpened(row.document_no)} />) },
          ]} />
      </Card>
      {opened && <DocumentEditor documentNo={opened} branches={branches} onClose={() => setOpened(null)} />}
    </Space>
  )
}
