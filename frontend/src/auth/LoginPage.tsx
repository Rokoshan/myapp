import { LockOutlined, UserOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Form, Input, Typography } from 'antd'
import { useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router'
import { api } from '../api/client'
import { errorMessage } from '../lib/errors'
import { setUser, useUser, type PortalUser } from './sessionStore'

export function LoginPage() {
  const user = useUser()
  const navigate = useNavigate()
  const location = useLocation()
  const client = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const from: unknown = location.state?.from
  const target = typeof from === 'string' && from.startsWith('/') && !from.startsWith('//') && from !== '/login' ? from : '/'
  if (user) return <Navigate to={target} replace />
  const login = async (values: { username: string; password: string }) => {
    setBusy(true)
    setError(null)
    try {
      const result = await api.post<PortalUser>('/api/v1/auth/login', values)
      client.clear()
      setUser(result)
      navigate(target, { replace: true })
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <main className="login-shell">
      <section className="login-intro">
        <div className="brand-mark">HZ</div>
        <div className="eyebrow">HAVE A ZEED</div>
        <h1>One portal.<br />Every ingredient.<br />Better decisions.</h1>
        <p>พื้นที่ทำงานสำหรับสูตรอาหารและต้นทุนวัตถุดิบ<br />เข้าถึงข้อมูลที่รับผิดชอบได้ในที่เดียว</p>
        <div className="login-badges"><span>Recipes</span><span>Material Cost</span><span>Food Cost · Coming soon</span></div>
      </section>
      <section className="login-form-panel">
        <div className="eyebrow">WELCOME BACK</div>
        <Typography.Title level={2}>Have a Zeed Portal</Typography.Title>
        <Typography.Paragraph type="secondary">เข้าสู่ระบบด้วยบัญชีที่ผู้ดูแลกำหนดให้</Typography.Paragraph>
        {error && <Alert type="error" showIcon title={error} style={{ marginBottom: 20 }} />}
        <Form layout="vertical" onFinish={(values) => void login(values)} requiredMark={false}>
          <Form.Item name="username" label="Username" rules={[{ required: true, message: 'กรุณากรอก Username' }]}>
            <Input prefix={<UserOutlined />} size="large" autoComplete="username" maxLength={64} placeholder="Username" />
          </Form.Item>
          <Form.Item name="password" label="Password" rules={[{ required: true, message: 'กรุณากรอก Password' }]}>
            <Input.Password prefix={<LockOutlined />} size="large" autoComplete="current-password" maxLength={256} placeholder="Password" />
          </Form.Item>
          <Button type="primary" htmlType="submit" size="large" block loading={busy}>เข้าสู่ระบบ</Button>
        </Form>
        <p className="login-note">หากต้องการบัญชีหรือปรับสิทธิ์ กรุณาติดต่อผู้ดูแลระบบ</p>
      </section>
    </main>
  )
}
