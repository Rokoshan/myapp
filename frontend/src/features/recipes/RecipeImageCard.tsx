import { DeleteOutlined, UploadOutlined } from '@ant-design/icons'
import { App, Button, Card, Empty, Image, Popconfirm, Space, Typography, Upload } from 'antd'
import type { RecipeVersion } from '../../api/types'
import { errorMessage } from '../../lib/errors'
import { useDeleteVersionImage, useUploadVersionImage, versionImageUrl } from './api'

const ACCEPT = 'image/jpeg,image/png,image/webp'
const MAX_BYTES = 5 * 1024 * 1024

export function RecipeImageCard({ version, readOnly }: { version?: RecipeVersion; readOnly: boolean }) {
  const { message } = App.useApp()
  const upload = useUploadVersionImage(version?.id ?? 0)
  const remove = useDeleteVersionImage(version?.id ?? 0)
  const image = version?.image

  const onFile = (file: File) => {
    if (!ACCEPT.split(',').includes(file.type)) message.error('รองรับเฉพาะรูป JPG, PNG หรือ WebP')
    else if (file.size > MAX_BYTES) message.error('รูปต้องมีขนาดไม่เกิน 5 MB')
    else
      upload.mutate(file, {
        onSuccess: () => message.success('บันทึกรูปแล้ว'),
        onError: (error) => message.error(errorMessage(error)),
      })
    return false
  }

  return (
    <Card
      title="รูปเมนู"
      style={{ marginBottom: 16 }}
      extra={
        version &&
        !readOnly && (
          <Space wrap>
            <Upload accept={ACCEPT} showUploadList={false} beforeUpload={onFile}>
              <Button icon={<UploadOutlined />} loading={upload.isPending}>
                {image ? 'เปลี่ยนรูป' : 'อัปโหลดรูป'}
              </Button>
            </Upload>
            {image && (
              <Popconfirm
                title="ลบรูปเมนูของเวอร์ชันนี้?"
                okText="ลบ"
                cancelText="ยกเลิก"
                onConfirm={() =>
                  remove.mutateAsync().then(
                    () => message.success('ลบรูปแล้ว'),
                    (error) => message.error(errorMessage(error)),
                  )
                }
              >
                <Button danger icon={<DeleteOutlined />} loading={remove.isPending}>
                  ลบรูป
                </Button>
              </Popconfirm>
            )}
          </Space>
        )
      }
    >
      {!version ? (
        <Typography.Text type="secondary">บันทึกร่างก่อนจึงจะใส่รูปได้</Typography.Text>
      ) : image ? (
        <Image
          src={versionImageUrl(version.id, image.id)}
          alt={version.recipe_name}
          style={{ maxWidth: 360, maxHeight: 360, objectFit: 'contain' }}
        />
      ) : (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={readOnly ? 'ไม่มีรูป' : 'ยังไม่มีรูป (JPG, PNG หรือ WebP ไม่เกิน 5 MB)'}
        />
      )}
    </Card>
  )
}
