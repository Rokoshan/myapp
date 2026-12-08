import { useQuery } from '@tanstack/react-query'
import { Button, Result, Spin } from 'antd'
import { Link, Navigate, Outlet, useLocation } from 'react-router'
import { api, ApiError } from '../api/client'
import { ErrorAlert } from '../components/ErrorAlert'
import { setUser, useUser, type Permission, type PortalUser } from './sessionStore'

export function SessionLoader() {
  const user = useUser()
  const query = useQuery({
    queryKey: ['portal-session'],
    enabled: user === undefined,
    queryFn: async () => {
      try {
        const result = await api.get<PortalUser>('/api/v1/auth/me')
        setUser(result)
        return result
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          setUser(null)
          return null
        }
        throw error
      }
    },
    retry: false,
  })
  if (user === undefined) {
    return <div className="session-loading">{query.error
      ? <><ErrorAlert error={query.error} /><Button onClick={() => void query.refetch()}>ลองใหม่</Button></>
      : <Spin size="large" />}</div>
  }
  return <Outlet />
}

export function RequireLogin() {
  const user = useUser()
  const location = useLocation()
  return user ? <Outlet /> : <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
}

export function RequirePermission({ permission, admin = false }: { permission?: Permission; admin?: boolean }) {
  const user = useUser()
  if (user && (!admin || user.admin) && (!permission || user.permissions.includes(permission))) return <Outlet />
  return <Result status="403" title="ไม่มีสิทธิ์เข้าถึงหน้านี้"
    extra={<Link to="/"><Button type="primary">กลับหน้า Portal</Button></Link>} />
}
