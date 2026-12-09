import { App, Form, Input, Modal, Radio, Switch } from 'antd'
import { useNavigate } from 'react-router'
import type { RecipeType } from '../../api/types'
import { useRecipeScopes } from '../../auth/sessionStore'
import { errorMessage } from '../../lib/errors'
import { recipeTypeLabel } from '../../lib/format'
import { BranchSelect } from '../branches/BranchSelect'
import { IngredientSelect } from '../ingredients/IngredientSelect'
import { useCreateRecipe } from './api'

interface Values {
  recipe_code: string
  recipe_type: RecipeType
  branch_key: string | null
  produces_material: boolean
  output_material_code?: string
}

export function CreateRecipeModal({
  open,
  defaultType,
  onClose,
}: {
  open: boolean
  defaultType?: RecipeType
  onClose: () => void
}) {
  const { message } = App.useApp()
  const navigate = useNavigate()
  const create = useCreateRecipe()
  const scopes = useRecipeScopes()
  const [form] = Form.useForm<Values>()
  const recipeType = Form.useWatch('recipe_type', form)
  const producesMaterial = Form.useWatch('produces_material', form)
  const needsOutput = recipeType === 'CENTRAL_KITCHEN' || producesMaterial

  const submit = async () => {
    const values = await form.validateFields()
    const isKitchen = values.recipe_type === 'CENTRAL_KITCHEN'
    try {
      const recipe = await create.mutateAsync({
        recipe_code: values.recipe_code.trim().toUpperCase(),
        recipe_type: values.recipe_type,
        branch_key: isKitchen ? null : values.branch_key,
        output_material_code: isKitchen || values.produces_material ? (values.output_material_code ?? null) : null,
      })
      message.success('สร้างสูตรแล้ว กรุณาใส่ส่วนผสมของเวอร์ชันแรก')
      onClose()
      navigate(`/recipes/${recipe.id}/versions/new`)
    } catch (error) {
      message.error(errorMessage(error))
    }
  }

  return (
    <Modal
      title="สร้างสูตรใหม่"
      open={open}
      okText="สร้าง"
      cancelText="ยกเลิก"
      confirmLoading={create.isPending}
      destroyOnHidden
      onOk={submit}
      onCancel={onClose}
    >
      <Form<Values>
        form={form}
        layout="vertical"
        preserve={false}
        initialValues={{
          recipe_type: defaultType && scopes.includes(defaultType) ? defaultType : scopes[0],
          branch_key: null,
          produces_material: false,
        }}
      >
        <Form.Item
          name="recipe_code"
          label="รหัสสูตร"
          extra="เช่น BR-SOMTAM-THAI หรือ CK-SAUCE-A ใช้ซ้ำไม่ได้และแก้ไม่ได้ภายหลัง"
          rules={[
            { required: true, whitespace: true, message: 'กรุณาใส่รหัสสูตร' },
            { max: 50 },
            { pattern: /^[A-Za-z0-9._-]+$/, message: 'ใช้ได้เฉพาะ A-Z 0-9 . _ -' },
          ]}
        >
          <Input style={{ textTransform: 'uppercase' }} />
        </Form.Item>
        <Form.Item name="recipe_type" label="ประเภท">
          <Radio.Group
            optionType="button"
            buttonStyle="solid"
            options={scopes.map((scope) => ({ value: scope, label: recipeTypeLabel[scope] }))}
          />
        </Form.Item>
        {recipeType === 'BRANCH' && (
          <>
            <Form.Item name="branch_key" label="ใช้กับสาขา">
              <BranchSelect />
            </Form.Item>
            <Form.Item
              name="produces_material"
              label="ผลิตเป็นวัตถุดิบ (Semi-finished)"
              valuePropName="checked"
              extra="ปิดไว้สำหรับเมนูอาหาร เช่น ตำไทย"
            >
              <Switch />
            </Form.Item>
          </>
        )}
        {needsOutput && (
          <Form.Item
            name="output_material_code"
            label="วัตถุดิบที่ได้ (Output Material)"
            rules={[{ required: true, message: 'กรุณาเลือกวัตถุดิบที่ได้' }]}
          >
            <IngredientSelect />
          </Form.Item>
        )}
      </Form>
    </Modal>
  )
}
