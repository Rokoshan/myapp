import { CalculatorOutlined, FilePdfOutlined, FileProtectOutlined, SwapOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, App, Button, Card, Collapse, DatePicker, Descriptions, Empty, Flex, Form, Input, Modal, Select, Space, Table,
  Tag, Typography,
} from 'antd'
import dayjs from 'dayjs'
import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDate, formatMoney, formatQuantity } from '../../lib/format'

const PATH = '/api/v1/accounting-invoices'

interface Branch {
  branchkey: string
  name: string
}
interface Party {
  id: number
  name: string
  tax_id: string | null
  branch_label: string | null
  branchkey: string | null
  is_issuer: boolean
  is_customer: boolean
}
interface Options {
  branches: Branch[]
  parties: Party[]
  today: string
}
interface Line {
  material_code: string | null
  material_name: string | null
  quantity: string
  unit: string
  unit_price: string
  amount: string
}
interface Sheet {
  sheet_no: number
  title: string
  doc_no: string
  lines: Line[]
  subtotal: string
  vat: string
  total: string
}
interface Excluded {
  material_code: string
  material_name: string | null
  base_unit: string
  in_quantity: string
  out_quantity: string
  amount: string
}
interface BranchPreview {
  branch: Branch
  issued: boolean
  sheets: Sheet[]
  excluded: Excluded[]
  skipped_documents: string[]
  blockers: string[]
}
interface Preview {
  year: number
  month: number
  branches: BranchPreview[]
}
interface Invoice {
  id: number
  set_id: number
  doc_no: string
  seq: number
  sheet_no: number
  status: 'ISSUED' | 'CANCELLED'
  issue_date: string
  total: string
  title: string | null
  customer_name: string | null
  branchkey: string
  cancel_reason: string | null
  receipt_id: number | null
  receipt_no: string | null
  receipt_date: string | null
}
interface PartyChoice {
  issuer_id?: number
  customer_id?: number
}
interface ReplaceForm {
  issue_date: dayjs.Dayjs
  reason: string
  issuer_id?: number
  customer_id?: number
}
interface ReceiptForm {
  issue_date: dayjs.Dayjs
  note?: string
}

const ready = (item: BranchPreview) => !item.issued && !item.blockers.length && item.sheets.length > 0
const partyOptions = (items: Party[]) => items.map((party) => ({
  value: party.id, label: [party.name, party.branch_label].filter(Boolean).join(' · '),
}))

export function AccountingInvoicesPage() {
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const [month, setMonth] = useState(() => dayjs().subtract(1, 'month').startOf('month'))
  const [branchkeys, setBranchkeys] = useState<string[]>([])
  const [issueDate, setIssueDate] = useState(() => dayjs())
  const [choices, setChoices] = useState<Record<string, PartyChoice>>({})
  const [preview, setPreview] = useState<Preview | null>(null)
  const [replacing, setReplacing] = useState<Invoice | null>(null)
  const [paying, setPaying] = useState<Invoice | null>(null)
  const [replaceForm] = Form.useForm<ReplaceForm>()
  const [receiptForm] = Form.useForm<ReceiptForm>()
  const year = month.year()
  const monthNo = month.month() + 1

  const options = useQuery({ queryKey: ['accounting-invoice-options'], queryFn: () => api.get<Options>(`${PATH}/options`) })
  const invoices = useQuery({
    queryKey: ['accounting-invoices', year, monthNo],
    queryFn: () => api.get<{ invoices: Invoice[] }>(PATH, { year, month: monthNo }),
  })
  const parties = useMemo(() => options.data?.parties ?? [], [options.data])
  const issuers = useMemo(() => parties.filter((party) => party.is_issuer), [parties])
  const customers = useMemo(() => parties.filter((party) => party.is_customer), [parties])
  const branchName = useMemo(() => Object.fromEntries((options.data?.branches ?? []).map((b) => [b.branchkey, b.name])),
    [options.data])
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['accounting-invoices'] })
  const setChoice = (branchkey: string, change: PartyChoice) =>
    setChoices((current) => ({ ...current, [branchkey]: { ...current[branchkey], ...change } }))

  const previewMutation = useMutation({
    mutationFn: () => api.post<Preview>(`${PATH}/preview`, { year, month: monthNo, branchkeys }),
    onSuccess: (result) => {
      setPreview(result)
      setChoices((current) => Object.fromEntries(result.branches.map(({ branch }) => [branch.branchkey, {
        issuer_id: current[branch.branchkey]?.issuer_id ?? issuers[0]?.id,
        customer_id: current[branch.branchkey]?.customer_id
          ?? customers.find((party) => party.branchkey === branch.branchkey)?.id,
      }])))
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const issueMutation = useMutation({
    mutationFn: (data: Preview) => api.post<{ invoices: { doc_no: string }[] }>(`${PATH}/issue`, {
      year: data.year, month: data.month, issue_date: issueDate.format('YYYY-MM-DD'),
      branches: data.branches.map(({ branch }) => ({ branchkey: branch.branchkey, ...choices[branch.branchkey] })),
    }),
    onSuccess: async (result) => {
      message.success(`ออกเอกสารแล้ว ${result.invoices.length} ฉบับ`)
      setPreview(null)
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const replaceMutation = useMutation({
    mutationFn: ({ invoice, values }: { invoice: Invoice; values: ReplaceForm }) => api.post<{ doc_no: string }>(
      `${PATH}/invoices/${invoice.id}/replace`, { ...values, issue_date: values.issue_date.format('YYYY-MM-DD') }),
    onSuccess: async (result) => {
      message.success(`ออกฉบับแทนเลขที่ ${result.doc_no} แล้ว`)
      setReplacing(null)
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const receiptMutation = useMutation({
    mutationFn: ({ invoice, values }: { invoice: Invoice; values: ReceiptForm }) => api.post<{ doc_no: string }>(
      `${PATH}/invoices/${invoice.id}/receipt`, { ...values, issue_date: values.issue_date.format('YYYY-MM-DD') }),
    onSuccess: async (result) => {
      message.success(`ออกใบเสร็จเลขที่ ${result.doc_no} แล้ว`)
      setPaying(null)
      await refresh()
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const download = (path: string, filename: string) => {
    api.download(path, filename).catch((error: unknown) => message.error(errorMessage(error)))
  }

  const current = preview && preview.year === year && preview.month === monthNo ? preview : null
  const allReady = !!current && current.branches.every(ready)
    && current.branches.every(({ branch }) => choices[branch.branchkey]?.issuer_id && choices[branch.branchkey]?.customer_id)
  const confirmIssue = () => {
    if (!current) return
    const count = current.branches.reduce((sum, item) => sum + item.sheets.length, 0)
    modal.confirm({
      title: `ออกเอกสาร ${count} ฉบับ (${current.branches.length} สาขา) ลงวันที่ ${issueDate.format('DD/MM/YYYY')}?`,
      content: 'เอกสารจะถูก Freeze หลังบันทึก แก้ไขได้โดยออกฉบับแทนเท่านั้น (ใช้เลขใหม่ และเก็บฉบับเดิมเป็นยกเลิก)',
      okText: 'ออกเอกสาร',
      onOk: () => issueMutation.mutateAsync(current),
    })
  }
  const sets = useMemo(() => {
    const seen = new Map<number, string>()
    for (const invoice of invoices.data?.invoices ?? []) seen.set(invoice.set_id, invoice.branchkey)
    return [...seen.entries()]
  }, [invoices.data])

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>Accounting Invoice</Typography.Title>
      {options.error && <ErrorAlert error={options.error} />}
      {options.data && (!issuers.length || !customers.length) && (
        <Alert type="warning" showIcon message="ยังไม่มีข้อมูลผู้ออกเอกสารหรือลูกค้า"
          description="เพิ่มข้อมูลในตาราง accounting_parties (ดูตัวอย่างใน backend/db/mysql/migrate_accounting_invoices.sql) แล้วโหลดหน้านี้ใหม่" />
      )}
      <Card title="ออกใบส่งของ / ใบแจ้งหนี้ / ใบกำกับภาษี" size="small">
        <Flex wrap gap="middle" align="center">
          <Space>
            <span>ข้อมูลเดือน</span>
            <DatePicker picker="month" aria-label="เดือนของข้อมูล" value={month} format="MM/YYYY" allowClear={false}
              onChange={(value) => value && setMonth(value.startOf('month'))} />
          </Space>
          <Select mode="multiple" allowClear style={{ minWidth: 360 }} placeholder="เลือกสาขา" value={branchkeys}
            loading={options.isLoading} maxTagCount="responsive" onChange={setBranchkeys}
            options={(options.data?.branches ?? []).map((b) => ({ value: b.branchkey, label: `${b.branchkey} · ${b.name}` }))} />
          <Space>
            <span>วันที่ออกเอกสาร</span>
            <DatePicker aria-label="วันที่ออกเอกสาร" value={issueDate} format="DD/MM/YYYY" allowClear={false}
              onChange={(value) => value && setIssueDate(value)} />
          </Space>
          <Button icon={<CalculatorOutlined />} disabled={!branchkeys.length} loading={previewMutation.isPending}
            onClick={() => previewMutation.mutate()}>คำนวณตัวอย่าง</Button>
          <Button type="primary" icon={<FileProtectOutlined />} disabled={!allReady} loading={issueMutation.isPending}
            onClick={confirmIssue}>ออกเอกสาร</Button>
        </Flex>
        {current && !allReady && (
          <Alert style={{ marginTop: 12 }} type="warning" showIcon
            message="ออกเอกสารได้เมื่อทุกสาขาที่คำนวณไม่มีปัญหา ยังไม่เคยออกในเดือนนี้ มีรายการ และเลือกผู้ออกเอกสารกับลูกค้าแล้ว (ออกพร้อมกันทั้งหมด)" />
        )}
      </Card>

      {current?.branches.map((item) => (
        <Card key={item.branch.branchkey} size="small" title={<Space>
          <span>{item.branch.branchkey} · {item.branch.name}</span>
          {item.issued ? <Tag color="blue">ออกเอกสารเดือนนี้แล้ว</Tag>
            : item.blockers.length ? <Tag color="red">มีปัญหา {item.blockers.length}</Tag>
              : item.sheets.length ? <Tag color="green">พร้อมออก {item.sheets.length} ฉบับ</Tag> : <Tag>ไม่มีรายการ</Tag>}
        </Space>}>
          <Flex wrap gap="middle" style={{ marginBottom: 12 }}>
            <Select style={{ width: 320 }} placeholder="ผู้ออกเอกสาร" options={partyOptions(issuers)}
              value={choices[item.branch.branchkey]?.issuer_id}
              onChange={(issuer_id: number) => setChoice(item.branch.branchkey, { issuer_id })} />
            <Select style={{ width: 320 }} placeholder="ลูกค้า" options={partyOptions(customers)}
              value={choices[item.branch.branchkey]?.customer_id}
              onChange={(customer_id: number) => setChoice(item.branch.branchkey, { customer_id })} />
          </Flex>
          {item.blockers.length > 0 && (
            <Alert type="error" showIcon style={{ marginBottom: 12 }} message="ต้องแก้ไขก่อนออกเอกสาร"
              description={<ul style={{ margin: 0, paddingLeft: 20 }}>{item.blockers.map((text) => <li key={text}>{text}</li>)}</ul>} />
          )}
          {item.skipped_documents.length > 0 && (
            <Alert type="info" showIcon style={{ marginBottom: 12 }}
              message={`ไม่นับ ${item.skipped_documents.length} เอกสารที่เลขไม่ตรงรูปแบบ`}
              description={item.skipped_documents.join(', ')} />
          )}
          <Collapse size="small" items={[
            ...item.sheets.map((sheet) => ({
              key: `sheet-${sheet.sheet_no}`,
              label: <Space wrap>
                <b>{sheet.doc_no}</b><span>แผ่นที่ {sheet.sheet_no} · {sheet.title}</span>
                <Tag>{sheet.lines.length} รายการ</Tag><span>รวมทั้งสิ้น {formatMoney(sheet.total)}</span>
              </Space>,
              children: <SheetTable sheet={sheet} />,
            })),
            ...(item.excluded.length ? [{
              key: 'excluded',
              label: <Space><span>รายการที่ตัดออก (ยอดสุทธิติดลบหรือเป็นศูนย์)</span><Tag>{item.excluded.length}</Tag></Space>,
              children: <ExcludedTable rows={item.excluded} />,
            }] : []),
          ]} />
        </Card>
      ))}

      <Card size="small" title={`เอกสารที่ออกแล้ว ข้อมูลเดือน ${month.format('MM/YYYY')}`} extra={<Space wrap>
        {sets.map(([setId, key]) => (
          <Button key={setId} size="small" icon={<FilePdfOutlined />}
            onClick={() => download(`${PATH}/sets/${setId}/pdf`, `set-${key}-${month.format('YYYY-MM')}.pdf`)}>
            PDF ทั้งชุด {branchName[key] ?? key}
          </Button>
        ))}
      </Space>}>
        {invoices.error && <ErrorAlert error={invoices.error} />}
        <Table<Invoice> rowKey="id" size="small" loading={invoices.isLoading} dataSource={invoices.data?.invoices}
          pagination={false} scroll={{ x: 1300 }} locale={{ emptyText: <Empty description="ยังไม่มีเอกสาร" /> }} columns={[
            { title: 'สาขา', dataIndex: 'branchkey', width: 160, render: (key: string) => `${key} · ${branchName[key] ?? ''}` },
            { title: 'เลขที่', dataIndex: 'doc_no', width: 120 },
            { title: 'หมวด', key: 'title', render: (_, row) => `แผ่นที่ ${row.sheet_no} · ${row.title ?? ''}` },
            { title: 'ลูกค้า', dataIndex: 'customer_name' },
            { title: 'วันที่', dataIndex: 'issue_date', width: 100, render: formatDate },
            { title: 'ยอดรวม', dataIndex: 'total', width: 120, align: 'right', render: formatMoney },
            { title: 'สถานะ', key: 'status', width: 90, render: (_, row) => (row.status === 'CANCELLED'
              ? <Tag color="red" title={row.cancel_reason ?? undefined}>ยกเลิก</Tag> : <Tag color="green">ใช้งาน</Tag>) },
            { title: 'ใบเสร็จ', key: 'receipt', width: 200, render: (_, row) => (row.receipt_id ? (
              <Button size="small" type="link" icon={<FilePdfOutlined />}
                onClick={() => download(`${PATH}/receipts/${row.receipt_id}/pdf`, `${row.receipt_no}.pdf`)}>
                {row.receipt_no} ({formatDate(row.receipt_date)})
              </Button>
            ) : '-') },
            { title: '', key: 'actions', width: 290, render: (_, row) => (
              <Space size="small">
                <Button size="small" icon={<FilePdfOutlined />}
                  onClick={() => download(`${PATH}/invoices/${row.id}/pdf`, `${row.doc_no}.pdf`)}>PDF</Button>
                {row.status === 'ISSUED' && !row.receipt_id && <>
                  <Button size="small" onClick={() => {
                    receiptForm.setFieldsValue({ issue_date: dayjs(), note: undefined })
                    setPaying(row)
                  }}>ออกใบเสร็จ</Button>
                  <Button size="small" icon={<SwapOutlined />} onClick={() => {
                    replaceForm.setFieldsValue({ issue_date: dayjs(), reason: '', issuer_id: undefined, customer_id: undefined })
                    setReplacing(row)
                  }}>ออกฉบับแทน</Button>
                </>}
              </Space>
            ) },
          ]} />
      </Card>

      <Modal title={`ออกฉบับแทน ${replacing?.doc_no ?? ''}`} open={!!replacing} okText="ออกฉบับแทน" forceRender
        confirmLoading={replaceMutation.isPending} onCancel={() => setReplacing(null)}
        onOk={() => replaceForm.validateFields().then((values) => replacing && replaceMutation.mutate({ invoice: replacing, values }))}>
        <Alert type="warning" showIcon style={{ marginBottom: 12 }}
          message="คำนวณแผ่นนี้ใหม่จากข้อมูลปัจจุบัน ออกเลขใหม่ และเก็บฉบับเดิมเป็นยกเลิก" />
        <Form form={replaceForm} layout="vertical">
          <Form.Item name="issue_date" label="วันที่ออกเอกสาร" rules={[{ required: true }]}>
            <DatePicker format="DD/MM/YYYY" allowClear={false} />
          </Form.Item>
          <Form.Item name="reason" label="เหตุผลที่ยกเลิกฉบับเดิม" rules={[{ required: true, whitespace: true, message: 'กรอกเหตุผล' }]}>
            <Input.TextArea maxLength={500} rows={2} />
          </Form.Item>
          <Form.Item name="issuer_id" label="ผู้ออกเอกสาร (ว่าง = ใช้ของฉบับเดิม)">
            <Select allowClear options={partyOptions(issuers)} />
          </Form.Item>
          <Form.Item name="customer_id" label="ลูกค้า (ว่าง = ใช้ของฉบับเดิม)">
            <Select allowClear options={partyOptions(customers)} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal title={`ออกใบเสร็จรับเงิน ${paying?.doc_no ?? ''}`} open={!!paying} okText="ออกใบเสร็จ" forceRender
        confirmLoading={receiptMutation.isPending} onCancel={() => setPaying(null)}
        onOk={() => receiptForm.validateFields().then((values) => paying && receiptMutation.mutate({ invoice: paying, values }))}>
        {paying && <Descriptions size="small" column={1} style={{ marginBottom: 12 }} items={[
          { key: 'total', label: 'ยอดรับชำระ', children: formatMoney(paying.total) },
          { key: 'date', label: 'วันที่ใบแจ้งหนี้', children: formatDate(paying.issue_date) },
        ]} />}
        <Form form={receiptForm} layout="vertical">
          <Form.Item name="issue_date" label="วันที่ออกใบเสร็จ (เดือนนี้ใช้ในเลขใบเสร็จ)" rules={[{ required: true }]}>
            <DatePicker format="DD/MM/YYYY" allowClear={false} />
          </Form.Item>
          <Form.Item name="note" label="หมายเหตุ">
            <Input maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  )
}

function SheetTable({ sheet }: { sheet: Sheet }) {
  const totals: [string, string][] = [['รวมเป็นเงิน', sheet.subtotal], ['ภาษีมูลค่าเพิ่ม 7%', sheet.vat], ['รวมทั้งสิ้น', sheet.total]]
  return (
    <Table<Line & { key: number }> rowKey="key" size="small" pagination={false}
      dataSource={sheet.lines.map((line, index) => ({ ...line, key: index + 1 }))} columns={[
        { title: '#', dataIndex: 'key', width: 50 },
        { title: 'รหัส', dataIndex: 'material_code', width: 120, render: (v: string | null) => v ?? '-' },
        { title: 'รายการ', dataIndex: 'material_name' },
        { title: 'จำนวน', dataIndex: 'quantity', align: 'right', width: 110, render: formatQuantity },
        { title: 'หน่วย', dataIndex: 'unit', width: 90 },
        { title: 'ราคาต่อหน่วย', dataIndex: 'unit_price', align: 'right', width: 120, render: formatQuantity },
        { title: 'จำนวนเงิน', dataIndex: 'amount', align: 'right', width: 130, render: formatMoney },
      ]} summary={() => (
        <>
          {totals.map(([label, value]) => (
            <Table.Summary.Row key={label}>
              <Table.Summary.Cell index={0} colSpan={6} align="right">{label}</Table.Summary.Cell>
              <Table.Summary.Cell index={1} align="right"><b>{formatMoney(value)}</b></Table.Summary.Cell>
            </Table.Summary.Row>
          ))}
        </>
      )} />
  )
}

function ExcludedTable({ rows }: { rows: Excluded[] }) {
  return (
    <Table<Excluded> rowKey="material_code" size="small" pagination={false} dataSource={rows} columns={[
      { title: 'รหัส', dataIndex: 'material_code', width: 120 },
      { title: 'รายการ', dataIndex: 'material_name' },
      { title: 'รับเข้า', dataIndex: 'in_quantity', align: 'right', render: (v: string, r) => `${formatQuantity(v)} ${r.base_unit}` },
      { title: 'โอนออก', dataIndex: 'out_quantity', align: 'right', render: (v: string, r) => `${formatQuantity(v)} ${r.base_unit}` },
      { title: 'ยอดเงินสุทธิ', dataIndex: 'amount', align: 'right', render: formatMoney },
    ]} />
  )
}
