import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Popconfirm, Space, Table, Tag } from 'antd'
import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { api } from '../../api/client'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatDate, formatDateTime } from '../../lib/format'

interface MissingBranch { branch: string; detected_at: string; skipped_by: string | null; skipped_at: string | null }
interface MissingState { week: string; status: string | null; can_change: boolean; reason: string | null; branches: MissingBranch[] }

const PATH = '/api/v1/weekly-orders/missing-branches'

export function WeeklyOrderMissingBranchesPage() {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [params] = useSearchParams()
  const week = params.get('week') ?? undefined
  const action = params.get('action')
  const [selected, setSelected] = useState<string[]>([])
  const query = useQuery({
    queryKey: ['weekly-orders', 'missing-branches', week],
    queryFn: () => api.get<MissingState>(PATH, { week }),
  })
  const mutation = useMutation({
    mutationFn: (body: { week: string; branches: string[]; skip: boolean }) => api.put<MissingState>(PATH, body),
    onSuccess: (state, body) => {
      client.setQueryData(['weekly-orders', 'missing-branches', week], state)
      setSelected([])
      message.success(body.skip ? 'ยืนยันแล้ว ระบบจะข้ามสาขาที่เลือกในรอบถัดไป' : 'เปลี่ยนเป็นรอสาขาสั่งแล้ว')
    },
    onError: (error) => message.error(errorMessage(error)),
  })
  const state = query.data
  const change = (branches: string[], skip: boolean) => state && mutation.mutate({ week: state.week, branches, skip })
  const waiting = state?.branches.filter((b) => !b.skipped_by) ?? []

  return (
    <>
      <section className="page-heading"><div className="eyebrow">WEEKLY ORDERS · ADMIN</div><h1>สาขาที่ยังไม่สั่งสินค้า</h1>
        <p>สัปดาห์จัดส่งเริ่ม {state ? formatDate(state.week) : '-'} · ยืนยันเฉพาะสาขาที่ไม่สั่งจริงในสัปดาห์นี้</p></section>
      {query.error && <ErrorAlert error={query.error} />}
      {action === 'wait' && <Alert type="info" showIcon style={{ marginBottom: 16 }}
        title="รอสาขาสั่ง: ไม่ต้องดำเนินการเพิ่ม ระบบจะตรวจสอบใหม่ในรอบถัดไป (ภายในประมาณ 2 ชั่วโมง)" />}
      {action === 'skip' && state?.can_change && waiting.length > 0 && <Alert type="warning" showIcon style={{ marginBottom: 16 }}
        title="เลือกสาขาที่ไม่สั่งจริง แล้วกด “ยืนยันสาขาไม่สั่ง” ระบบจะดึงข้อมูลโดยไม่รอสาขานั้นในรอบถัดไป" />}
      {state?.reason && <Alert type="error" showIcon style={{ marginBottom: 16 }} title={state.reason} />}
      <Card loading={query.isLoading} extra={
        <Popconfirm title={`ยืนยันว่า ${selected.join(', ')} ไม่สั่งสินค้าสัปดาห์นี้?`} okText="ยืนยัน" cancelText="ยกเลิก"
          disabled={!selected.length} onConfirm={() => change(selected, true)}>
          <Button type="primary" disabled={!state?.can_change || !selected.length} loading={mutation.isPending}>
            ยืนยันสาขาไม่สั่ง ({selected.length})
          </Button>
        </Popconfirm>}>
        <Table<MissingBranch> rowKey="branch" dataSource={state?.branches ?? []} pagination={false}
          locale={{ emptyText: 'ไม่มีสาขาที่ค้างการสั่งในรอบดึงข้อมูลล่าสุด' }}
          rowSelection={state?.can_change ? {
            selectedRowKeys: selected, onChange: (keys) => setSelected(keys as string[]),
            getCheckboxProps: (row) => ({ disabled: Boolean(row.skipped_by) }),
          } : undefined}
          columns={[
            { title: 'สาขา', dataIndex: 'branch' },
            { title: 'พบว่ายังไม่สั่งเมื่อ', dataIndex: 'detected_at', render: formatDateTime },
            { title: 'สถานะ', render: (_, row) => row.skipped_by
              ? <Space orientation="vertical" size={0}><Tag color="green">ยืนยันไม่สั่ง</Tag>
                <small>{row.skipped_by} · {formatDateTime(row.skipped_at)}</small></Space>
              : <Tag color="gold">รอสาขาสั่ง</Tag> },
            { title: '', align: 'right', render: (_, row) => row.skipped_by && state?.can_change &&
              <Button size="small" loading={mutation.isPending} onClick={() => change([row.branch], false)}>กลับไปรอสาขาสั่ง</Button> },
          ]} />
      </Card>
    </>
  )
}
