import { KeyOutlined, LogoutOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { Button, Layout, Menu, Space, theme } from 'antd'
import { useEffect, useState } from 'react'
import { Link, Outlet, useLocation } from 'react-router'
import { setApiKey, useApiKey } from '../auth/apiKeyStore'
import { ApiKeyModal } from './ApiKeyModal'

export function AppLayout() {
  const { pathname } = useLocation()
  const apiKey = useApiKey()
  const queryClient = useQueryClient()
  const [keyOpen, setKeyOpen] = useState(false)
  // Pages stay mounted after a 401 clears the key, so unsaved editor data survives re-entering it.
  const [unlocked, setUnlocked] = useState(!!apiKey)
  if (apiKey && !unlocked) setUnlocked(true)
  const { token } = theme.useToken()
  const selected = pathname.startsWith('/recipe-imports') ? 'imports' : pathname.startsWith('/recipe') ? 'recipes' : ''

  useEffect(() => {
    if (apiKey) void queryClient.invalidateQueries()
  }, [apiKey, queryClient])

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Layout.Header style={{ display: 'flex', alignItems: 'center', gap: 24 }}>
        <Link to="/recipes" style={{ color: token.colorWhite, fontWeight: 600, fontSize: 18, whiteSpace: 'nowrap' }}>
          Recipe Costing
        </Link>
        <Menu
          theme="dark"
          mode="horizontal"
          selectedKeys={[selected]}
          items={[
            { key: 'recipes', label: <Link to="/recipes">สูตรอาหาร</Link> },
            { key: 'imports', label: <Link to="/recipe-imports">นำเข้าสูตร (Excel)</Link> },
          ]}
          style={{ flex: 1, minWidth: 0 }}
        />
        <Space>
          <Button icon={<KeyOutlined />} onClick={() => setKeyOpen(true)}>
            API Key
          </Button>
          {apiKey && <Button icon={<LogoutOutlined />} onClick={() => setApiKey(null)} title="ล้าง API Key" />}
        </Space>
      </Layout.Header>
      <Layout.Content style={{ padding: 24 }}>
        <div style={{ maxWidth: 1400, margin: '0 auto' }}>
          {unlocked && <Outlet />}
        </div>
      </Layout.Content>
      <ApiKeyModal open={keyOpen} onClose={() => setKeyOpen(false)} />
    </Layout>
  )
}
