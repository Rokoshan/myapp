import { Alert, App, Button, DatePicker, Input, Modal, Space, Table, Tag, Typography } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import type { RecipeType } from '../../api/types'
import { ErrorAlert } from '../../components/ErrorAlert'
import { ScopeToggle } from '../../components/ScopeToggle'
import { errorMessage } from '../../lib/errors'
import { formatDate, formatDateTime } from '../../lib/format'
import { type BulkPublishResult, type PendingDraft, useBulkPublish, useRecipeDrafts } from './api'

interface Props {
  open: boolean
  scopes: RecipeType[]
  defaultType: RecipeType
  onClose: () => void
}

/** Pick pending drafts of one scope, then publish them all with one effective date. */
export function BulkPublishModal({ open, scopes, defaultType, onClose }: Props) {
  const { message } = App.useApp()
  const [recipeType, setRecipeType] = useState<RecipeType>(defaultType)
  const [selected, setSelected] = useState<number[]>([])
  const [search, setSearch] = useState('')
  const [step, setStep] = useState<'select' | 'date' | 'result'>('select')
  const [effectiveFrom, setEffectiveFrom] = useState<Dayjs | null>(dayjs().add(1, 'day'))
  const [result, setResult] = useState<BulkPublishResult | null>(null)
  const drafts = useRecipeDrafts(recipeType, open)
  const publish = useBulkPublish()
  const isBranch = recipeType === 'BRANCH'

  const items = useMemo(() => {
    const text = search.trim().toLowerCase()
    const all = drafts.data?.items ?? []
    return text ? all.filter((d) => `${d.recipe_code} ${d.recipe_name}`.toLowerCase().includes(text)) : all
  }, [drafts.data, search])
  const chosen = (drafts.data?.items ?? []).filter((d) => selected.includes(d.id))
  const sameDay = effectiveFrom
    ? chosen.filter((d) => d.last_effective_from === effectiveFrom.format('YYYY-MM-DD'))
    : []

  const close = () => {
    setSelected([])
    setSearch('')
    setStep('select')
    setResult(null)
    onClose()
  }

  const submit = async () => {
    if (!effectiveFrom) return
    try {
      const response = await publish.mutateAsync({
        effective_from: effectiveFrom.format('YYYY-MM-DD'),
        items: chosen.map((d) => ({ version_id: d.id, lock_version: d.lock_version })),
      })
      setResult(response)
      setSelected([])
      setStep('result')
      if (!response.failed) message.success(`Publish ${response.published} ร่างแล้ว`)
    } catch (error) {
      message.error(errorMessage(error))
    }
  }

  const footer = step === 'select' ? [
    <Button key="cancel" onClick={close}>ปิด</Button>,
    <Button key="next" type="primary" disabled={!chosen.length} onClick={() => setStep('date')}>
      อนุมัติที่เลือก ({chosen.length})
    </Button>,
  ] : step === 'date' ? [
    <Button key="back" disabled={publish.isPending} onClick={() => setStep('select')}>ย้อนกลับ</Button>,
    <Button key="publish" type="primary" loading={publish.isPending} disabled={!effectiveFrom} onClick={submit}>
      ยืนยัน Publish {chosen.length} ร่าง
    </Button>,
  ] : [<Button key="close" type="primary" onClick={close}>ปิด</Button>]

  return (
    <Modal title="อนุมัติร่าง (Publish หลายร่าง)" open={open} width={1000} footer={footer} destroyOnHidden
      maskClosable={!publish.isPending} closable={!publish.isPending} onCancel={close}>
      {step === 'select' && (
        <Space orientation="vertical" size={12} style={{ width: '100%' }}>
          <Space wrap>
            <ScopeToggle scopes={scopes} value={recipeType} onChange={(value) => {
              setRecipeType(value)
              setSelected([])
            }} />
            <Input.Search allowClear placeholder="ค้นหารหัส / ชื่อสูตร" style={{ width: 280 }} value={search}
              onChange={(e) => setSearch(e.target.value)} />
          </Space>
          <ErrorAlert error={drafts.error} />
          <Table<PendingDraft>
            rowKey="id" size="small" loading={drafts.isFetching} dataSource={items}
            pagination={{ pageSize: 50, hideOnSinglePage: true }} scroll={{ x: 850, y: 420 }}
            rowSelection={{ selectedRowKeys: selected, preserveSelectedRowKeys: true,
              onChange: (keys) => setSelected(keys as number[]) }}
            locale={{ emptyText: 'ไม่มีร่างที่รอการอนุมัติ' }}
            columns={[
              { title: 'รหัสสูตร', dataIndex: 'recipe_code', width: 130,
                render: (code: string, row) => <Link to={`/recipe-versions/${row.id}`} target="_blank">{code}</Link> },
              { title: 'ชื่อสูตร', dataIndex: 'recipe_name', render: (name: string, row) => (
                <Space size={4} wrap>{name}<Tag>V{row.version_no}</Tag>{!row.is_active && <Tag>ปิดใช้งาน</Tag>}</Space>) },
              ...(isBranch ? [{ title: 'สาขา', dataIndex: 'branch_key', width: 90,
                render: (b: string | null) => b ?? 'มาตรฐาน' }] : []),
              { title: 'หมายเหตุการแก้ไข', dataIndex: 'change_note', ellipsis: true,
                render: (note: string | null) => note ?? '-' },
              { title: 'มีผลล่าสุด', dataIndex: 'last_effective_from', width: 110,
                render: (d: string | null) => d ? formatDate(d) : '-' },
              { title: 'สร้างโดย', width: 160, render: (_, row) => (
                <Space orientation="vertical" size={0}>{formatDateTime(row.created_at)}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>{row.created_by}</Typography.Text></Space>) },
            ]}
          />
        </Space>
      )}
      {step === 'date' && (
        <Space orientation="vertical" size={12} style={{ width: '100%' }}>
          <Typography.Text>
            Publish {chosen.length} ร่างของ{isBranch ? 'สาขา' : 'ครัวกลาง'} โดยทุกรายการมีผลตั้งแต่วันที่เดียวกัน
          </Typography.Text>
          <DatePicker format="DD/MM/YYYY" value={effectiveFrom} onChange={setEffectiveFrom} style={{ width: 240 }} />
          {sameDay.length > 0 && (
            <Alert type="warning" showIcon title={`${sameDay.map((d) => d.recipe_code).join(', ')} มีเวอร์ชันที่มีผลวันนี้อยู่แล้ว จะ Publish ไม่สำเร็จ`} />)}
          <Typography.Text type="secondary">
            หลัง Publish จะแก้ไขสูตรเหล่านี้ไม่ได้ แต่ละร่าง Publish แยกกัน หากร่างใดไม่สำเร็จ ร่างอื่นยังคง Publish ตามปกติ
          </Typography.Text>
          <Typography.Text type="secondary">{chosen.map((d) => d.recipe_code).join(', ')}</Typography.Text>
        </Space>
      )}
      {step === 'result' && result && (
        <Space orientation="vertical" size={12} style={{ width: '100%' }}>
          <Alert type={result.failed ? 'warning' : 'success'} showIcon
            title={`Publish สำเร็จ ${result.published} ร่าง${result.failed ? ` · ไม่สำเร็จ ${result.failed} ร่าง` : ''} (มีผล ${formatDate(result.effective_from)})`} />
          <Table rowKey="version_id" size="small" pagination={false} dataSource={result.items} scroll={{ y: 420 }}
            columns={[
              { title: 'รหัสสูตร', dataIndex: 'recipe_code', width: 130, render: (code: string | null) => code ?? '-' },
              { title: 'ชื่อสูตร', render: (_, row) => row.recipe_name
                ? `${row.recipe_name}${row.version_no ? ` (V${row.version_no})` : ''}` : '-' },
              { title: 'ผล', width: 360, render: (_, row) => row.ok
                ? <Space size={4}><Tag color="green">สำเร็จ</Tag>
                  {row.cost_complete === false && <Tag color="orange">ต้นทุนไม่ครบ</Tag>}</Space>
                : <Space size={4} align="start"><Tag color="red">ไม่สำเร็จ</Tag>
                  <Typography.Text type="danger">{row.error}</Typography.Text></Space> },
            ]} />
        </Space>
      )}
    </Modal>
  )
}
