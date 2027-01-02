import { LogoutOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { App, Button, Layout, Menu, type MenuProps, Space, Tag } from 'antd'
import { useState } from 'react'
import { Link, Outlet, useLocation } from 'react-router'
import { api, ApiError } from '../api/client'
import { type Permission, setUser, useUser, wastePermissions, withdrawalPermissions } from '../auth/sessionStore'
import { errorMessage } from '../lib/errors'

type MenuItem = Required<MenuProps>['items'][number]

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
    : pathname.startsWith('/waste') ? '/waste'
    : pathname.startsWith('/food-cost') ? '/food-cost'
    : pathname.startsWith('/set-menus') ? '/set-menus'
    : pathname.startsWith('/order-templates') ? '/order-templates'
    : pathname.startsWith('/stock-movement') ? '/stock-movement'
    : pathname.startsWith('/stock-display-units') ? '/stock-display-units'
    : pathname.startsWith('/stock-continuity-exclusions') ? '/stock-continuity-exclusions'
    : pathname.startsWith('/users') ? '/users'
    : pathname.startsWith('/pnl-equipment') ? '/pnl-equipment'
    : pathname.startsWith('/ending-mockup-import') ? '/ending-mockup-import'
    : pathname.startsWith('/document-edits') ? '/document-edits'
    : pathname.startsWith('/accounting-invoices') ? '/accounting-invoices'
    : pathname.startsWith('/accounting-settings') ? '/accounting-settings'
    : pathname.startsWith('/pnl') ? '/pnl'
    : pathname.startsWith('/ingredients') ? '/ingredients' : '/'
  const has = (permission: Permission) => user?.permissions.includes(permission) ?? false
  const link = (path: string, label: string) => ({ key: path, label: <Link to={path}>{label}</Link> })
  const group = (key: string, label: string, children: (MenuItem | false)[]) => {
    const items = children.filter((item): item is MenuItem => !!item)
    return items.length ? [{ key, label, children: items }] : []
  }
  const items: MenuItem[] = [
    link('/', 'Portal'),
    ...group('recipes-group', 'Recipes', [
      has('recipes.view') && link('/recipes', 'Recipes'),
      has('recipes.edit') && link('/recipe-imports', 'Recipe Import'),
    ]),
    ...group('records-group', 'Records', [
      wastePermissions.some(has) && link('/waste', 'Waste'),
      !!user?.admin && link('/pnl-equipment', 'Restaurant Equipment'),
      !!user?.admin && link('/document-edits', 'POS Document Edits'),
    ]),
    ...group('reports-group', 'Reports', [
      has('food_cost.view') && link('/food-cost', 'Food Cost'),
      withdrawalPermissions.some(has) && link('/withdrawals', 'Transfer'),
      has('stock_movement.view') && link('/stock-movement', 'Stock Movement'),
      has('pnl.view') && link('/pnl', 'P&L'),
      !!user?.admin && link('/accounting-invoices', 'Accounting Invoice'),
    ]),
    ...group('ingredients-group', 'Ingredients', [
      !!user?.admin && link('/ingredients', 'Ingredients'),
      has('material_cost.view') && link('/material-cost', 'Material Cost'),
    ]),
    ...group('settings-group', 'Settings', !user?.admin ? [] : [
      link('/recipe-display-names', 'Name in PDF'),
      link('/set-menus', 'Set Menu'),
      link('/order-templates', 'Order From'),
      link('/stock-display-units', 'Stock Display Unit'),
      link('/stock-continuity-exclusions', 'Sales Continuity'),
      link('/accounting-settings', 'Accounting Invoice'),
      link('/ending-mockup-import', 'Ending Mockup Import'),
    ]),
    ...(user?.admin ? [link('/users', 'Users')] : []),
  ]
  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Layout.Header className="portal-header">
        <Link to="/" className="portal-brand"><span className="brand-mark small">HZ</span><span>Have a Zeed <b>Portal</b></span></Link>
        <Space>
          <Tag color={user?.admin ? 'volcano' : 'default'}>{user?.username}{user?.admin ? ' · Admin' : ''}</Tag>
          <Button icon={<LogoutOutlined />} loading={busy} onClick={() => void logout()}>Log out</Button>
        </Space>
      </Layout.Header>
      <Menu mode="horizontal" triggerSubMenuAction="click" selectedKeys={[selected]} className="portal-menu"
        items={items} />
      <Layout.Content className="portal-content"><div style={{ maxWidth: 1400, margin: '0 auto' }}><Outlet /></div></Layout.Content>
      <Layout.Footer style={{ textAlign: 'center', color: '#8a8178' }}>Have a Zeed Portal · Recipes &amp; Cost Management</Layout.Footer>
    </Layout>
  )
}
