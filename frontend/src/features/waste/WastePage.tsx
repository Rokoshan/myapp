import { App, Button, Card, DatePicker, InputNumber, Modal, Popconfirm, Segmented, Select, Space, Table, Tag, Typography } from 'antd'
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import dayjs from 'dayjs'
import { useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { formatDate, formatDateTime, formatMoney } from '../../lib/format'

const PATH = '/api/v1/waste'
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Bangkok' }).format(new Date())
const dateText = (value: dayjs.Dayjs) => value.format('YYYY-MM-DD')
const scaled = (value: string, digits: number) => {
  const [whole, fraction = ''] = value.split('.')
  return BigInt(whole + fraction.padEnd(digits, '0'))
}
const centsText = (cents: bigint) => `${cents / 100n}.${String(cents % 100n).padStart(2, '0')}`
interface Branch { code: string; name: string }
interface Material { material_code: string; material_name: string | null; material_unit: string | null }
interface Unit { code: string; name: string; unit_price: string }
interface Quote extends Material { unit: string; unit_price: string; price_date: string; units: Unit[] }
interface Line extends Material { unit_price: string; price_date: string; quantity: string; amount: string; line_no: number }
interface Summary {
  id: number
  document_no: string
  document_date: string
  total: string
  status: Status
  revision: number
  created_by: string
  confirmed_by: string | null
  confirmed_at: string | null
  cancelled_by: string | null
  cancelled_at: string | null
}
interface Document extends Summary { lines: Line[] }
interface Entry { key: number; code: string; quantity: string | null; unit: string | null }
type Status = 'DRAFT' | 'CONFIRMED' | 'CANCELLED'
const STATUS: Record<Status, { label: string; color: string }> = {
  DRAFT: { label: 'ร่าง', color: 'gold' },
  CONFIRMED: { label: 'ยืนยันแล้ว', color: 'green' },
  CANCELLED: { label: 'ยกเลิก', color: 'default' },
}
const selectedUnit = (quote: Quote | undefined, unit: string | null) =>
  quote?.units.find((item) => unit != null && (item.code === unit || item.name === unit))
  ?? quote?.units.find((item) => item.code === quote.unit)
const statusTag = (status: Status) => <Tag color={STATUS[status].color}>{STATUS[status].label}</Tag>
const actionBy = (row: Summary) => row.status === 'CONFIRMED'
  ? { label: 'ยืนยันโดย', by: row.confirmed_by, at: row.confirmed_at }
  : row.status === 'CANCELLED' ? { label: 'ยกเลิกโดย', by: row.cancelled_by, at: row.cancelled_at } : null

function Editor({ branch, initial, close }: { branch: string; initial: Document | null; close: () => void }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const path = `${PATH}/${encodeURIComponent(branch)}`
  const [saved, setSaved] = useState(initial)
  const [date, setDate] = useState(initial?.document_date ?? today())
  const [entries, setEntries] = useState<Entry[]>(() => initial?.lines.map((l) =>
    ({ key: l.line_no, code: l.material_code, quantity: l.quantity, unit: l.material_unit }))
    ?? [{ key: 1, code: '', quantity: null, unit: null }])
  const [dirty, setDirty] = useState(!initial)
  const locked = !!saved && saved.status !== 'DRAFT'
  const catalog = useQuery({ queryKey: ['waste-materials', branch],
    queryFn: () => api.get<Material[]>(`${path}/materials`), enabled: !locked })
  const codes = [...new Set(entries.map((entry) => entry.code).filter(Boolean))]
  const quoteQueries = useQueries({ queries: codes.map((code) => ({
    queryKey: ['waste-price', branch, date, code],
    queryFn: () => api.get<Quote>(`${path}/price`, { code, day: date }),
    enabled: !locked && dirty,
    retry: false,
  })) })
  const accept = (data: Document) => {
    setSaved(data)
    setDirty(false)
    void client.invalidateQueries({ queryKey: ['waste-documents', branch] })
    client.setQueryData(['waste-document', branch, data.id], data)
  }
  const save = useMutation({
    mutationFn: () => {
      const body = { document_date: date, lines: entries.map((entry) =>
        ({ material_code: entry.code, quantity: entry.quantity,
          unit: selectedUnit(quoteFor(entry.code), entry.unit)?.code ?? entry.unit })) }
      return saved ? api.put<Document>(`${path}/documents/${saved.id}`, { ...body, revision: saved.revision })
        : api.post<Document>(`${path}/documents`, body)
    },
    onSuccess: (data) => { accept(data); message.success('บันทึกเอกสาร Waste แล้ว') },
  })
  const confirm = useMutation({
    mutationFn: (doc: Document) => api.post<Document>(`${path}/documents/${doc.id}/confirm`, { revision: doc.revision }),
    onSuccess: (data) => { accept(data); message.success('ยืนยันเอกสาร Waste แล้ว') },
  })
  const busy = save.isPending || confirm.isPending
  const change = (key: number, patch: Partial<Pick<Entry, 'code' | 'quantity' | 'unit'>>) => {
    setEntries((rows) => rows.map((row) => row.key === key ? { ...row, ...patch } : row))
    setDirty(true)
  }
  const options = catalog.data?.map((row) => ({
    value: row.material_code, label: `${row.material_code} · ${row.material_name ?? ''}`,
  }))
  const quoteFor = (code: string) => quoteQueries[codes.indexOf(code)]?.data
  const amounts = entries.map((row) => {
    const price = selectedUnit(quoteFor(row.code), row.unit)?.unit_price
    // Quantity has 3 decimals; price has 4. Round half up from 7 decimal places to cents.
    return price != null && row.quantity && /^\d{1,9}(\.\d{1,3})?$/.test(row.quantity) && Number(row.quantity) > 0
      ? (scaled(row.quantity, 3) * scaled(price, 4) + 50000n) / 100000n : null
  })
  const ready = entries.length > 0 && amounts.every((amount) => amount != null)
  const total = dirty ? (ready ? centsText(amounts.reduce<bigint>((sum, amount) => sum + (amount ?? 0n), 0n)) : null)
    : saved?.total

  return (
    <Modal open width={1000} title={`เอกสาร Waste · ${saved?.document_no ?? 'ออกเลขเมื่อบันทึก'}`}
      onCancel={close} closable={!busy} maskClosable={false} keyboard={!busy}
      footer={[
        <Button key="close" disabled={busy} onClick={close}>ปิด</Button>,
        !locked && <Button key="save" type="primary" loading={save.isPending} onClick={() => save.mutate()}
          disabled={busy || !dirty || !ready}>บันทึก</Button>,
        !locked && <Popconfirm key="confirm" title="ยืนยันแล้วจะไม่สามารถแก้ไขเอกสารได้"
          okText="ยืนยัน" cancelText="ยกเลิก" disabled={!saved || dirty || busy}
          onConfirm={() => { if (saved) confirm.mutate(saved) }}>
          <Button loading={confirm.isPending} disabled={!saved || dirty || busy}>ยืนยัน</Button>
        </Popconfirm>,
      ]}>
      <Space wrap style={{ marginBottom: 16 }}>
        <Typography.Text strong>วันที่เอกสาร</Typography.Text>
        <DatePicker aria-label="วันที่เอกสาร" value={dayjs(date)} format="DD/MM/YYYY" allowClear={false}
          disabled={!!saved || busy} onChange={(value) => { if (value) { setDate(dateText(value)); setDirty(true) } }} />
        {saved && statusTag(saved.status)}
        {saved && actionBy(saved) && <Typography.Text type="secondary">
          {actionBy(saved)?.label} {actionBy(saved)?.by ?? '-'} · {formatDateTime(actionBy(saved)?.at)}
        </Typography.Text>}
      </Space>
      <ErrorAlert error={catalog.error ?? save.error ?? confirm.error} />
      <Table rowKey="key" dataSource={entries} pagination={false} size="small" scroll={{ x: 700 }}
        columns={[
          { title: 'วัตถุดิบ', width: 340, render: (_, row, index) => {
            const label = saved?.lines[index]?.material_name
            return locked ? `${row.code} · ${label ?? ''}` : (
              <Select aria-label={`วัตถุดิบ บรรทัด ${index + 1}`} showSearch optionFilterProp="label"
                placeholder="ค้นหารหัสหรือชื่อ" style={{ width: '100%' }} value={row.code || undefined}
                options={options} disabled={busy} loading={catalog.isFetching}
                onChange={(code: string) => change(row.key, { code, unit: null })} />
            )
          } },
          { title: 'หน่วย / ราคาต่อหน่วย', width: 230, render: (_, row, index) => {
            const query = quoteQueries[codes.indexOf(row.code)]
            if (!dirty) {
              const line = saved?.lines[index]
              return line ? <Space direction="vertical" size={0}>
                <span>{line.material_unit} · {Number(line.unit_price).toLocaleString('th-TH', { maximumFractionDigits: 4 })} บาท</span>
                <Typography.Text type="secondary">มีผล {formatDate(line.price_date)}</Typography.Text>
              </Space> : '-'
            }
            if (query?.error) return <ErrorAlert error={query.error} />
            if (query?.isFetching) return 'กำลังโหลดราคา...'
            const quote = query?.data
            const unit = selectedUnit(quote, row.unit)
            return quote && unit ? <Space direction="vertical" size={0}>
              <Select aria-label={`หน่วย บรรทัด ${index + 1}`} size="small" style={{ minWidth: 120 }}
                value={unit.code} disabled={busy}
                options={quote.units.map((item) => ({ value: item.code, label: item.name }))}
                onChange={(value: string) => change(row.key, { unit: value })} />
              <span>{Number(unit.unit_price).toLocaleString('th-TH', { maximumFractionDigits: 4 })} บาท / {unit.name}</span>
              <Typography.Text type="secondary">มีผล {formatDate(quote.price_date)}</Typography.Text>
            </Space> : '-'
          } },
          { title: 'จำนวน', width: 130, render: (_, row, index) => locked ? row.quantity : (
            <InputNumber aria-label={`จำนวน บรรทัด ${index + 1}`} stringMode min="0.001" max="999999999.999"
              step="0.001" precision={3} value={row.quantity} disabled={busy}
              onChange={(quantity) => change(row.key, { quantity })} />
          ) },
          { title: 'มูลค่า (บาท)', align: 'right', render: (_, __, index) => {
            const cents = amounts[index]
            return formatMoney(dirty ? (cents == null ? null : centsText(cents)) : saved?.lines[index]?.amount)
          } },
          ...(!locked ? [{ title: '', width: 65, render: (_: unknown, row: Entry) => (
            <Button type="link" danger disabled={busy || entries.length === 1} onClick={() => {
              setEntries((rows) => rows.filter((entry) => entry.key !== row.key)); setDirty(true)
            }}>ลบ</Button>
          ) }] : []),
        ]} />
      <Space wrap style={{ display: 'flex', justifyContent: 'space-between', marginTop: 16 }}>
        {!locked && <Button disabled={busy || entries.length >= 200} onClick={() => {
          setEntries((rows) => [...rows,
            { key: Math.max(...rows.map((row) => row.key)) + 1, code: '', quantity: null, unit: null }])
          setDirty(true)
        }}>เพิ่มรายการ</Button>}
        <Typography.Text strong>{dirty ? 'ยอดรวมก่อนบันทึก' : 'ยอดรวม'}: {formatMoney(total)} บาท</Typography.Text>
      </Space>
    </Modal>
  )
}

export function WastePage() {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [scope, setScope] = useState<'CK' | 'BRANCH'>()
  const [selection, setSelection] = useState<string>()
  const [status, setStatus] = useState<Status | 'ALL'>('ALL')
  const [range, setRange] = useState<[dayjs.Dayjs, dayjs.Dayjs]>(() => {
    const day = dayjs(today())
    return [day.startOf('month'), day.endOf('month')]
  })
  const [editor, setEditor] = useState<number | 'new' | null>(null)
  const branches = useQuery({ queryKey: ['waste-branches'],
    queryFn: () => api.get<Branch[]>(`${PATH}/branches`) })
  const choices = branches.data?.filter((b) => b.code !== 'CK') ?? []
  const hasCk = branches.data?.some((b) => b.code === 'CK')
  const currentScope = scope ?? (hasCk ? 'CK' : 'BRANCH')
  const branch = currentScope === 'CK' ? (hasCk ? 'CK' : '') : selection ?? choices[0]?.code ?? ''
  const path = `${PATH}/${encodeURIComponent(branch)}`
  const [start, end] = range.map(dateText)
  const list = useQuery({ queryKey: ['waste-documents', branch, start, end], enabled: !!branch,
    queryFn: () => api.get<Summary[]>(`${path}/documents`, { start, end }) })
  const detail = useQuery({ queryKey: ['waste-document', branch, editor],
    queryFn: () => api.get<Document>(`${path}/documents/${editor}`), enabled: !!branch && typeof editor === 'number' })
  const cancel = useMutation({
    mutationFn: (row: Summary) => api.post<Document>(`${path}/documents/${row.id}/cancel`, { revision: row.revision }),
    onSuccess: (data) => {
      void client.invalidateQueries({ queryKey: ['waste-documents', branch] })
      client.setQueryData(['waste-document', branch, data.id], data)
      message.success(`ยกเลิกเอกสาร ${data.document_no} แล้ว`)
    },
  })
  const counts = (list.data ?? []).reduce<Record<string, number>>(
    (sum, row) => ({ ...sum, [row.status]: (sum[row.status] ?? 0) + 1 }), {})
  const rows = status === 'ALL' ? list.data : list.data?.filter((row) => row.status === status)
  return (
    <>
      <section className="page-heading"><div className="eyebrow">WASTE</div><h1>บันทึกยอด Waste</h1></section>
      <ErrorAlert error={branches.error ?? list.error ?? detail.error ?? cancel.error} />
      <Card>
        <Space wrap style={{ marginBottom: 16 }}>
          <Select aria-label="ประเภท Waste" value={currentScope} style={{ minWidth: 150 }}
            options={[...(hasCk ? [{ value: 'CK', label: 'Central Kitchen' }] : []),
              ...(choices.length ? [{ value: 'BRANCH', label: 'Branch' }] : [])]}
            onChange={(value: 'CK' | 'BRANCH') => { setScope(value); setEditor(null) }} />
          {currentScope === 'BRANCH' && <Select aria-label="สาขา" value={branch || undefined} placeholder="เลือกสาขา"
            style={{ minWidth: 180 }} options={choices.map((b) => ({ value: b.code, label: b.name }))}
            onChange={(value: string) => { setSelection(value); setEditor(null) }} />}
          <DatePicker.RangePicker aria-label="ช่วงวันที่เอกสาร" value={range} format="DD/MM/YYYY"
            allowClear={false} onChange={(value) => { if (value?.[0] && value[1]) setRange([value[0], value[1]]) }} />
          <Button type="primary" disabled={!branch} onClick={() => setEditor('new')}>สร้างเอกสาร</Button>
        </Space>
        <div style={{ marginBottom: 16 }}>
          <Segmented<Status | 'ALL'> aria-label="กรองสถานะเอกสาร" value={status} onChange={setStatus} options={[
            { value: 'ALL', label: `ทั้งหมด (${list.data?.length ?? 0})` },
            ...(Object.keys(STATUS) as Status[]).map((value) =>
              ({ value, label: `${STATUS[value].label} (${counts[value] ?? 0})` })),
          ]} />
        </div>
        <Table rowKey="id" loading={branches.isFetching || list.isFetching || detail.isFetching} dataSource={rows}
          scroll={{ x: 900 }}
          locale={{ emptyText: branch ? 'ไม่พบเอกสารในช่วงวันที่และสถานะที่เลือก' : 'ยังไม่มีสาขาที่ได้รับสิทธิ์ Waste' }}
          columns={[
            { title: 'เลขเอกสาร', dataIndex: 'document_no' },
            { title: 'วันที่', dataIndex: 'document_date', render: formatDate },
            { title: 'สถานะ', dataIndex: 'status', render: statusTag },
            { title: 'ยอดรวม (บาท)', dataIndex: 'total', align: 'right', render: (amount: string) => formatMoney(amount) },
            { title: 'สร้างโดย', dataIndex: 'created_by' },
            { title: 'ยืนยัน / ยกเลิกโดย', key: 'action_by', render: (_, row) => {
              const action = actionBy(row)
              return action ? <Space direction="vertical" size={0}>
                <span>{action.by ?? '-'}</span>
                <Typography.Text type="secondary">{formatDateTime(action.at)}</Typography.Text>
              </Space> : '-'
            } },
            { title: '', key: 'actions', align: 'right', render: (_, row) => (
              <Space>
                <Button onClick={() => setEditor(row.id)}>เปิดเอกสาร</Button>
                {row.status !== 'CANCELLED' && <Popconfirm title={`ยกเลิกเอกสาร ${row.document_no}?`}
                  description={row.status === 'CONFIRMED' ? 'เอกสารนี้ยืนยันแล้ว เมื่อยกเลิกจะไม่นับยอด Waste' : undefined}
                  okText="ยกเลิกเอกสาร" okButtonProps={{ danger: true }} cancelText="ไม่"
                  onConfirm={() => cancel.mutateAsync(row)}>
                  <Button danger loading={cancel.isPending && cancel.variables?.id === row.id}
                    disabled={cancel.isPending}>ยกเลิก</Button>
                </Popconfirm>}
              </Space>
            ) },
          ]} />
      </Card>
      {branch && (editor === 'new' || (typeof editor === 'number' && detail.data)) &&
        <Editor key={`${branch}:${editor}`} branch={branch} initial={editor === 'new' ? null : detail.data ?? null}
          close={() => setEditor(null)} />}
    </>
  )
}
