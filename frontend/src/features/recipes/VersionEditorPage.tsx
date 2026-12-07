import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  CalculatorOutlined,
  CopyOutlined,
  DeleteOutlined,
  FilePdfOutlined,
  PlusOutlined,
  SaveOutlined,
} from '@ant-design/icons'
import { zodResolver } from '@hookform/resolvers/zod'
import { useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  AutoComplete,
  Breadcrumb,
  Button,
  Card,
  Col,
  DatePicker,
  Flex,
  Form,
  Input,
  Row,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import dayjs from 'dayjs'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Controller, useFieldArray, useForm, useWatch } from 'react-hook-form'
import { Link, Navigate, useBlocker, useNavigate, useParams } from 'react-router'
import type { Ingredient, RecipeDetail, RecipeVersion } from '../../api/types'
import { usePermission } from '../../auth/sessionStore'
import { ErrorAlert } from '../../components/ErrorAlert'
import { errorMessage } from '../../lib/errors'
import { formatQuantity, recipeTypeLabel, statusLabel } from '../../lib/format'
import { BranchSelect } from '../branches/BranchSelect'
import { useIngredientsByCodes } from '../ingredients/api'
import { IngredientSelect } from '../ingredients/IngredientSelect'
import { recipeKeys, useCopyVersion, useCostPreview, useCreateDraft, useDownloadVersionPdf, useRecipe, useRecipeVersion, useUpdateDraft } from './api'
import { CostView } from './CostView'
import { RecipeImageCard } from './RecipeImageCard'
import { type DraftForm, draftSchema, emptyIngredient, toForm, toPayload } from './schemas'
import { DiscardModal, PublishModal } from './VersionModals'

const MENU_UNITS = ['PORTION', 'PLATE', 'BOWL', 'CUP', 'SET'].map((value) => ({ value }))

export function NewVersionPage() {
  const recipeId = Number(useParams().recipeId)
  const { data: recipe, isLoading, error } = useRecipe(recipeId)
  if (isLoading) return <Spin size="large" style={{ display: 'block', margin: 48 }} />
  if (!recipe) return <ErrorAlert error={error ?? new Error('ไม่พบสูตร')} />

  const draft = recipe.versions.find((v) => v.status === 'DRAFT')
  if (draft) return <Navigate to={`/recipe-versions/${draft.id}`} replace />
  return <VersionEditor recipe={recipe} />
}

export function VersionPage() {
  const versionId = Number(useParams().versionId)
  const versionQuery = useRecipeVersion(versionId)
  const recipeQuery = useRecipe(versionQuery.data?.recipe_id ?? 0, !!versionQuery.data)
  const version = versionQuery.data
  const recipe = recipeQuery.data

  if (versionQuery.isLoading || recipeQuery.isLoading) return <Spin size="large" style={{ display: 'block', margin: 48 }} />
  if (!version || !recipe) return <ErrorAlert error={versionQuery.error ?? recipeQuery.error ?? new Error('ไม่พบเวอร์ชัน')} />
  return <VersionEditor key={version.id} recipe={recipe} version={version} />
}

function VersionEditor({ recipe, version }: { recipe: RecipeDetail; version?: RecipeVersion }) {
  const canEdit = usePermission('recipes.edit')
  const canPublish = usePermission('recipes.publish')
  const { message } = App.useApp()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const readOnly = !canEdit || (!!version && version.status !== 'DRAFT')
  const outputCode = recipe.output_material_code

  const createDraft = useCreateDraft(recipe.id)
  const updateDraft = useUpdateDraft(version?.id ?? 0)
  const preview = useCostPreview(version?.id ?? 0)
  const copy = useCopyVersion()
  const pdf = useDownloadVersionPdf()
  const [publishOpen, setPublishOpen] = useState(false)
  const [discardOpen, setDiscardOpen] = useState(false)
  const [costDate, setCostDate] = useState(dayjs())
  const [costBranch, setCostBranch] = useState<string | null>(recipe.branch_key)
  const [picked, setPicked] = useState<Record<string, Ingredient>>({})

  const {
    control,
    handleSubmit,
    reset,
    setValue,
    getValues,
    formState: { errors, isDirty, isSubmitting },
  } = useForm<DraftForm>({
    resolver: zodResolver(draftSchema),
    defaultValues: toForm(version, { output_unit_code: outputCode ? '' : 'PORTION' }),
    disabled: readOnly,
  })
  const { fields, append, remove, move } = useFieldArray({ control, name: 'ingredients' })
  const lines = useWatch({ control, name: 'ingredients' })

  const codes = useMemo(
    () => [...(lines ?? []).map((l) => l.material_code), ...(outputCode ? [outputCode] : [])],
    [lines, outputCode],
  )
  const { data: loaded = [] } = useIngredientsByCodes(codes)
  const ingredientMap = useMemo(() => {
    const map: Record<string, Ingredient> = {}
    for (const item of loaded) map[item.code] = item
    return { ...map, ...picked }
  }, [loaded, picked])

  // Names saved in the formula keep history readable if MongoDB data changes later.
  const snapshotNames = useMemo(() => {
    const map: Record<string, string> = {}
    for (const line of version?.formula_json.ingredients ?? []) map[line.materialCode] = line.materialName
    return map
  }, [version])

  const outputIngredient = outputCode ? ingredientMap[outputCode] : undefined
  useEffect(() => {
    if (!readOnly && outputIngredient && !getValues('output_unit_code')) {
      setValue('output_unit_code', outputIngredient.baseUnit, { shouldDirty: true })
    }
  }, [outputIngredient, readOnly, getValues, setValue])

  // Set right before navigating after a successful save, when isDirty has not re-rendered yet.
  const skipBlock = useRef(false)
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      !skipBlock.current && isDirty && currentLocation.pathname !== nextLocation.pathname,
  )
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (window.confirm('มีการแก้ไขที่ยังไม่บันทึก ต้องการออกจากหน้านี้หรือไม่?')) blocker.proceed()
    else blocker.reset()
  }, [blocker])
  useEffect(() => {
    if (!isDirty) return
    const handler = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [isDirty])

  const submitDraft = async (values: DraftForm) => {
    const payload = toPayload(values)
    try {
      if (!version) {
        const created = await createDraft.mutateAsync(payload)
        message.success(`บันทึกร่าง V${created.version_no} แล้ว`)
        queryClient.setQueryData(recipeKeys.version(created.id), created)
        skipBlock.current = true
        navigate(`/recipe-versions/${created.id}`, { replace: true })
      } else {
        const updated = await updateDraft.mutateAsync({ ...payload, lock_version: version.lock_version })
        queryClient.setQueryData(recipeKeys.version(updated.id), updated)
        reset(toForm(updated, { output_unit_code: '' }))
        message.success('บันทึกแล้ว')
      }
    } catch (error) {
      message.error(errorMessage(error))
    }
  }
  const save = () => void handleSubmit(submitDraft)()

  const runPreview = handleSubmit((values) =>
    preview.mutate({
      ...toPayload(values),
      cost_date: costDate.format('YYYY-MM-DD'),
      branch_key: recipe.recipe_type === 'CENTRAL_KITCHEN' ? null : costBranch,
    }),
  )

  const downloadPdf = () => {
    if (!version) return
    pdf.mutate(
      {
        versionId: version.id,
        date: costDate.format('YYYY-MM-DD'),
        branch: recipe.recipe_type === 'CENTRAL_KITCHEN' ? null : costBranch,
        filename: `${recipe.recipe_code}-V${version.version_no}.pdf`,
      },
      { onError: (error) => message.error(errorMessage(error)) },
    )
  }

  const copyToDraft = async () => {
    if (!version) return
    try {
      const created = await copy.mutateAsync(version.id)
      navigate(`/recipe-versions/${created.id}`)
    } catch (error) {
      message.error(errorMessage(error))
    }
  }

  const unitOptions = (code: string) =>
    (ingredientMap[code]?.units ?? []).map((u) => ({
      value: u.code,
      label: u.name && u.name !== u.code ? `${u.code} (${u.name})` : u.code,
    }))

  const baseQuantity = (code: string, quantity: string, unitCode: string) => {
    const ingredient = ingredientMap[code]
    const unit = ingredient?.units.find((u) => u.code === unitCode)
    const qty = Number(quantity)
    if (!ingredient || !unit || !Number.isFinite(qty) || !quantity) return '-'
    return `${formatQuantity(String(qty * Number(unit.factorToBase)))} ${ingredient.baseUnit}`
  }

  const hasDraft = recipe.versions.some((v) => v.status === 'DRAFT')
  const status = version ? statusLabel[version.status] : statusLabel.DRAFT
  const ingredientsError = errors.ingredients?.root?.message ?? errors.ingredients?.message

  return (
    <>
      <Breadcrumb
        style={{ marginBottom: 16 }}
        items={[
          { title: <Link to="/recipes">สูตรอาหาร</Link> },
          { title: <Link to={`/recipes/${recipe.id}`}>{recipe.recipe_code}</Link> },
          { title: version ? `V${version.version_no}` : 'เวอร์ชันใหม่' },
        ]}
      />

      <Card
        title={
          <Space wrap>
            {recipe.recipe_code} {version ? `V${version.version_no}` : '(ร่างใหม่)'}
            <Tag color={status.color}>{status.text}</Tag>
            <Tag>{recipeTypeLabel[recipe.recipe_type]}</Tag>
            {version?.effective_from && <Tag color="green">มีผล {dayjs(version.effective_from).format('DD/MM/YYYY')}</Tag>}
          </Space>
        }
        extra={
          readOnly ? (
            canEdit && <Button icon={<CopyOutlined />} disabled={hasDraft} loading={copy.isPending} onClick={copyToDraft}>
              {hasDraft ? 'มีร่างอยู่แล้ว' : 'คัดลอกเป็นร่างใหม่'}
            </Button>
          ) : (
            <Space wrap>
              {version && canPublish && (
                <Button danger onClick={() => setDiscardOpen(true)}>
                  ยกเลิกร่าง
                </Button>
              )}
              {canPublish && <Button
                disabled={!version || isDirty}
                title={isDirty ? 'กรุณาบันทึกก่อน Publish' : undefined}
                onClick={() => setPublishOpen(true)}
              >
                Publish
              </Button>}
              <Button type="primary" icon={<SaveOutlined />} loading={isSubmitting} onClick={save}>
                บันทึกร่าง
              </Button>
            </Space>
          )
        }
        style={{ marginBottom: 16 }}
      >
        {readOnly && (
          <Alert
            type="info"
            showIcon
            title={canEdit ? "เวอร์ชันนี้แก้ไขไม่ได้ หากต้องการเปลี่ยนสูตรให้คัดลอกเป็นร่างใหม่" : "คุณมีสิทธิ์ดูสูตรอาหารเท่านั้น"}
            style={{ marginBottom: 16 }}
          />
        )}

        <Form layout="vertical" component="div">
          <Row gutter={16}>
            <Col xs={24} md={10}>
              <Form.Item label="ชื่อสูตร" required validateStatus={errors.recipe_name && 'error'} help={errors.recipe_name?.message}>
                <Controller control={control} name="recipe_name" render={({ field }) => <Input {...field} maxLength={255} />} />
              </Form.Item>
            </Col>
            <Col xs={12} md={4}>
              <Form.Item
                label="ปริมาณผลผลิต"
                required
                validateStatus={errors.output_quantity && 'error'}
                help={errors.output_quantity?.message}
                tooltip="ปริมาณที่ใช้ได้จริงหลังผลิต"
              >
                <Controller control={control} name="output_quantity" render={({ field }) => <Input {...field} inputMode="decimal" />} />
              </Form.Item>
            </Col>
            <Col xs={12} md={4}>
              <Form.Item label="หน่วยผลผลิต" required validateStatus={errors.output_unit_code && 'error'} help={errors.output_unit_code?.message}>
                <Controller
                  control={control}
                  name="output_unit_code"
                  render={({ field }) =>
                    outputCode ? (
                      <Select {...field} options={unitOptions(outputCode)} placeholder="เลือกหน่วย" />
                    ) : (
                      <AutoComplete {...field} options={MENU_UNITS} />
                    )
                  }
                />
              </Form.Item>
            </Col>
            <Col xs={24} md={6}>
              <Form.Item label="วัตถุดิบที่ได้">
                <Input
                  disabled
                  value={outputCode ? `${outputCode}${outputIngredient ? ` - ${outputIngredient.name}` : ''}` : 'เมนูอาหาร'}
                />
              </Form.Item>
            </Col>
          </Row>
        </Form>

        <Typography.Title level={5}>ส่วนผสม</Typography.Title>
        {ingredientsError && <Alert type="error" showIcon title={ingredientsError} style={{ marginBottom: 8 }} />}
        <Table
          rowKey="id"
          size="small"
          pagination={false}
          dataSource={fields}
          scroll={{ x: 1100 }}
          columns={[
            { title: '#', width: 48, render: (_, __, index) => index + 1 },
            {
              title: 'วัตถุดิบ',
              width: 320,
              render: (_, __, index) => (
                <Controller
                  control={control}
                  name={`ingredients.${index}.material_code`}
                  render={({ field, fieldState }) => (
                    <IngredientSelect
                      value={field.value}
                      disabled={field.disabled}
                      status={fieldState.error && 'error'}
                      known={
                        ingredientMap[field.value] ??
                        (snapshotNames[field.value] ? { code: field.value, name: snapshotNames[field.value] } : undefined)
                      }
                      onChange={(code, ingredient) => {
                        field.onChange(code)
                        if (ingredient) {
                          setPicked((prev) => ({ ...prev, [code]: ingredient }))
                          setValue(`ingredients.${index}.unit_code`, ingredient.baseUnit, { shouldDirty: true, shouldValidate: true })
                        }
                      }}
                    />
                  )}
                />
              ),
            },
            {
              title: 'ปริมาณ',
              width: 130,
              render: (_, __, index) => (
                <Controller
                  control={control}
                  name={`ingredients.${index}.quantity`}
                  render={({ field, fieldState }) => (
                    <Input {...field} inputMode="decimal" status={fieldState.error && 'error'} title={fieldState.error?.message} />
                  )}
                />
              ),
            },
            {
              title: 'หน่วย',
              width: 160,
              render: (_, __, index) => (
                <Controller
                  control={control}
                  name={`ingredients.${index}.unit_code`}
                  render={({ field, fieldState }) => (
                    <Select
                      {...field}
                      style={{ width: '100%' }}
                      status={fieldState.error && 'error'}
                      options={unitOptions(lines?.[index]?.material_code ?? '')}
                      placeholder="หน่วย"
                    />
                  )}
                />
              ),
            },
            {
              title: 'เท่ากับ (หน่วยฐาน)',
              width: 150,
              align: 'right',
              render: (_, __, index) => {
                const line = lines?.[index]
                return <Typography.Text type="secondary">{line ? baseQuantity(line.material_code, line.quantity, line.unit_code) : '-'}</Typography.Text>
              },
            },
            {
              title: (
                <Tooltip title="สัดส่วนที่ใช้ได้จริงหลังตัดแต่ง 0–1 เช่น 0.8 = เหลือ 80% (ว่าง = 1) ต้นทุนคิดจาก ปริมาณ ÷ yield">
                  Yield
                </Tooltip>
              ),
              width: 100,
              render: (_, __, index) => (
                <Controller
                  control={control}
                  name={`ingredients.${index}.yield_factor`}
                  render={({ field, fieldState }) => (
                    <Input
                      {...field}
                      inputMode="decimal"
                      placeholder="1"
                      status={fieldState.error && 'error'}
                      title={fieldState.error?.message}
                    />
                  )}
                />
              ),
            },
            {
              title: 'หมายเหตุ',
              render: (_, __, index) => (
                <Controller control={control} name={`ingredients.${index}.note`} render={({ field }) => <Input {...field} maxLength={500} />} />
              ),
            },
            {
              title: '',
              width: 120,
              render: (_, __, index) =>
                !readOnly && (
                  <Space size={4}>
                    <Button size="small" icon={<ArrowUpOutlined />} disabled={index === 0} onClick={() => move(index, index - 1)} />
                    <Button size="small" icon={<ArrowDownOutlined />} disabled={index === fields.length - 1} onClick={() => move(index, index + 1)} />
                    <Button size="small" danger icon={<DeleteOutlined />} disabled={fields.length === 1} onClick={() => remove(index)} />
                  </Space>
                ),
            },
          ]}
        />
        {!readOnly && (
          <Button type="dashed" block icon={<PlusOutlined />} style={{ marginTop: 8 }} onClick={() => append({ ...emptyIngredient })}>
            เพิ่มวัตถุดิบ
          </Button>
        )}

        <Form layout="vertical" component="div" style={{ marginTop: 16 }}>
          <Row gutter={16}>
            <Col xs={24} md={12}>
              <Form.Item label="วิธีทำ (หนึ่งขั้นตอนต่อบรรทัด)">
                <Controller control={control} name="instructions" render={({ field }) => <Input.TextArea {...field} rows={5} />} />
              </Form.Item>
            </Col>
            <Col xs={24} md={12}>
              <Form.Item label="หมายเหตุสูตร">
                <Controller control={control} name="note" render={({ field }) => <Input.TextArea {...field} rows={2} maxLength={1000} />} />
              </Form.Item>
              <Form.Item label="สิ่งที่เปลี่ยนในเวอร์ชันนี้">
                <Controller control={control} name="change_note" render={({ field }) => <Input.TextArea {...field} rows={2} maxLength={1000} />} />
              </Form.Item>
            </Col>
          </Row>
        </Form>
      </Card>

      {recipe.recipe_type === 'BRANCH' && !outputCode && <RecipeImageCard version={version} readOnly={readOnly} />}

      <Card
        title="คำนวณต้นทุน (ไม่บันทึก)"
        extra={
          <Flex gap={8} wrap>
            <DatePicker value={costDate} allowClear={false} format="DD/MM/YYYY" onChange={(d) => d && setCostDate(d)} />
            {recipe.recipe_type === 'BRANCH' && (
              <BranchSelect value={costBranch} onChange={setCostBranch} disabled={!!recipe.branch_key} />
            )}
            <Button icon={<CalculatorOutlined />} loading={preview.isPending} disabled={!version} onClick={runPreview}>
              คำนวณ
            </Button>
            <Button
              icon={<FilePdfOutlined />}
              loading={pdf.isPending}
              disabled={!version || isDirty}
              title={isDirty ? 'กรุณาบันทึกก่อนดาวน์โหลด PDF' : 'สูตร 1 หน้า A4 คิดต้นทุน ณ วันที่และสาขาที่เลือก'}
              onClick={downloadPdf}
            >
              PDF
            </Button>
          </Flex>
        }
      >
        {!version ? (
          <Typography.Text type="secondary">บันทึกร่างก่อนจึงจะคำนวณต้นทุนได้</Typography.Text>
        ) : preview.error ? (
          <ErrorAlert error={preview.error} />
        ) : preview.data ? (
          <CostView cost={preview.data} />
        ) : (
          <Typography.Text type="secondary">กดคำนวณเพื่อดูต้นทุนจากส่วนผสมในฟอร์ม ณ วันที่เลือก</Typography.Text>
        )}
      </Card>

      {version && (
        <>
          <PublishModal
            version={publishOpen ? version : null}
            onClose={() => setPublishOpen(false)}
            onDone={() => navigate(`/recipes/${recipe.id}`)}
          />
          <DiscardModal
            version={discardOpen ? version : null}
            onClose={() => setDiscardOpen(false)}
            onDone={() => {
              skipBlock.current = true
              navigate(`/recipes/${recipe.id}`)
            }}
          />
        </>
      )}
    </>
  )
}
