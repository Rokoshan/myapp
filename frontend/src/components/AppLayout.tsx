import { LogoutOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { App, Button, Layout, Menu, Space, Tag } from 'antd'
import { useState } from 'react'
import { Link, Outlet, useLocation } from 'react-router'
import { api, ApiError } from '../api/client'
import { setUser, useUser, withdrawalPermissions } from '../auth/sessionStore'
import { errorMessage } from '../lib/errors'

export function AppLayout() {
  const { pathname } = useLocation()
  const user = useUser()
  const queryClient = useQueryClient()
  const { message } = App.useApp()
  const [busy, setBusy] = useState(false)
  const logout = async () => {
    setBusy(true)
    try {
      await api.post('/api/v1/auth/logout')
      setUser(null)
      queryClient.clear()
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setUser(null)
        queryClient.clear()
      } else message.error(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }
  const selected = pathname.startsWith('/recipe-imports') ? '/recipe-imports'
    : pathname.startsWith('/recipe-display-names') ? '/recipe-display-names'
    : pathname.startsWith('/recipe') ? '/recipes'
    : pathname.startsWith('/material-cost') ? '/material-cost'
    : pathname.startsWith('/withdrawals') ? '/withdrawals'
    : pathname.startsWith('/food-cost') ? '/food-cost'
    : pathname.startsWith('/set-menus') ? '/set-menus'
    : pathname.startsWith('/users') ? '/users'
    : pathname.startsWith('/ingredients') ? '/ingredients' : '/'
  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Layout.Header className="portal-header">
        <Link to="/" className="portal-brand"><span className="brand-mark small">HZ</span><span>Have a Zeed <b>Portal</b></span></Link>
        <Space>
          <Tag color={user?.admin ? 'volcano' : 'default'}>{user?.username}{user?.admin ? ' · Admin' : ''}</Tag>
          <Button icon={<LogoutOutlined />} loading={busy} onClick={() => void logout()}>Log out</Button>
        </Space>
      </Layout.Header>
      <Menu mode="horizontal" selectedKeys={[selected]} className="portal-menu" items={[
        { key: '/', label: <Link to="/">Portal</Link> },
        ...(user?.permissions.includes('recipes.view') ? [{ key: '/recipes', label: <Link to="/recipes">Recipes</Link> }] : []),
        ...(user?.permissions.includes('recipes.edit') ? [{ key: '/recipe-imports', label: <Link to="/recipe-imports">Recipe Import</Link> }] : []),
        ...(user?.permissions.includes('recipes.view') ? [{ key: '/recipe-display-names', label: <Link to="/recipe-display-names">ชื่อใน PDF</Link> }] : []),
        ...(user?.permissions.includes('material_cost.view') ? [{ key: '/material-cost', label: <Link to="/material-cost">Material Cost</Link> }] : []),
        ...(user?.permissions.includes('food_cost.view') ? [{ key: '/food-cost', label: <Link to="/food-cost">Food Cost</Link> }] : []),
        ...(withdrawalPermissions.some((p) => user?.permissions.includes(p)) ? [{ key: '/withdrawals', label: <Link to="/withdrawals">ยอดเบิก</Link> }] : []),
                ...(user?.permissions.includes('food_cost.view') && user.permissions.includes('scope.branch')
                  ? [{ key: '/set-menus', label: <Link to="/set-menus">Set Menu</Link> }] : []),
        ...(user?.admin ? [{ key: '/ingredients', label: <Link to="/ingredients">Ingredients</Link> }] : []),
        ...(user?.admin ? [{ key: '/order-templates', label: <Link to="/order-templates">Order From</Link> }] : []),
        ...(user?.admin ? [{ key: '/users', label: <Link to="/users">Users</Link> }] : []),
      ]} />
      <Layout.Content className="portal-content"><div style={{ maxWidth: 1400, margin: '0 auto' }}><Outlet /></div></Layout.Content>
      <Layout.Footer style={{ textAlign: 'center', color: '#8a8178' }}>Have a Zeed Portal · Recipes &amp; Cost Management</Layout.Footer>
    </Layout>
  )
}
