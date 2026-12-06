import { Alert } from 'antd'
import { errorMessage } from '../lib/errors'

export function ErrorAlert({ error }: { error: unknown }) {
  if (!error) return null
  return (
    <Alert
      type="error"
      showIcon
      title={<span style={{ whiteSpace: 'pre-line' }}>{errorMessage(error)}</span>}
      style={{ marginBottom: 16 }}
    />
  )
}
