import { ArrowRightOutlined, BookOutlined, ExperimentOutlined, FundOutlined, LineChartOutlined, PieChartOutlined, ShoppingCartOutlined, TeamOutlined } from '@ant-design/icons'
import { Button, Card, Col, Row, Tag } from 'antd'
import { Link } from 'react-router'
import { useUser, wastePermissions, withdrawalPermissions } from '../auth/sessionStore'

export function PortalPage() {
  const user = useUser()
  const modules = [
    { title: 'Recipes', subtitle: 'สูตรอาหาร', description: 'จัดการสูตร เวอร์ชัน และต้นทุน พร้อมสิทธิ์ตามหน้าที่รับผิดชอบ', path: '/recipes', icon: <BookOutlined />, allowed: user?.permissions.includes('recipes.view') },
    { title: 'Material Cost', subtitle: 'ราคาวัตถุดิบ', description: 'ดูประวัติราคาต่อหน่วยรายเดือน เลือกวัตถุดิบทั้งหมดหรือเฉพาะรายการ', path: '/material-cost', icon: <LineChartOutlined />, allowed: user?.permissions.includes('material_cost.view') },
    { title: 'Ingredients', subtitle: 'จัดการวัตถุดิบ · Admin', description: 'เพิ่มวัตถุดิบ บันทึกราคา นำเข้า Excel และจัดการหน่วยสินค้า', path: '/ingredients', icon: <ExperimentOutlined />, allowed: user?.admin },
    { title: 'Food Cost', subtitle: 'ต้นทุนอาหาร', description: 'ต้นทุนสูตรครัวกลาง และ Food Cost % ของเมนูสาขาแยกตามหมวดหมู่', path: '/food-cost', icon: <PieChartOutlined />, allowed: user?.permissions.includes('food_cost.view') },
    { title: 'ยอดเบิกวัตถุดิบ', subtitle: 'เทียบยอดเบิกกับยอดขาย', description: 'ดูมูลค่าเบิกจาก Central Kitchen และ Branch แยกตาม Order From และ CostType', path: '/withdrawals', icon: <LineChartOutlined />,     allowed: withdrawalPermissions.some((p) => user?.permissions.includes(p)) },
    { title: 'Waste', subtitle: 'บันทึกวัตถุดิบสูญเสีย', description: 'สร้างและยืนยันเอกสาร Waste แยกตามครัวกลางและสาขา', path: '/waste', icon: <BookOutlined />, allowed: wastePermissions.some((p) => user?.permissions.includes(p)) },
    { title: 'P&L', subtitle: 'งบกำไรขาดทุนรายสาขา', description: 'รายได้ ต้นทุน ค่าใช้จ่าย และกำไรรายเดือนแยกสาขา พร้อมดูรายการที่มาของแต่ละยอด', path: '/pnl', icon: <FundOutlined />, allowed: user?.permissions.includes('pnl.view') },
    ...(user?.admin ? [{ title: 'Order From', subtitle: 'แหล่งสั่งวัตถุดิบ · Admin', description: 'Template สั่งของ CK / Store / Market / Weekly จาก POS และรายการ Supplier พร้อมเลือกแหล่งสั่ง', path: '/order-templates', icon: <ShoppingCartOutlined />, allowed: true }] : []),
    ...(user?.admin ? [{ title: 'Users', subtitle: 'ผู้ใช้และสิทธิ์ · Admin', description: 'เพิ่มผู้ใช้ กำหนดสิทธิ์ และขอบเขตข้อมูลครัวกลาง / สาขา', path: '/users', icon: <TeamOutlined />, allowed: true }] : []),
  ]
  return (
    <>
      <section className="portal-hero">
        <div className="eyebrow">YOUR WORKSPACE</div>
        <h1>สวัสดี, {user?.username}</h1>
        <p>เลือกพื้นที่ทำงานของคุณ · ข้อมูลและเครื่องมือที่เข้าถึงได้ตามสิทธิ์</p>
      </section>
      <Row gutter={[20, 20]}>
        {modules.map((module) => (
          <Col xs={24} md={12} xl={6} key={module.title}>
            <Card className={`module-card ${module.allowed ? '' : 'module-locked'}`}>
              <div className="module-icon">{module.icon}</div>
              <Tag color={module.allowed ? 'green' : 'default'}>{!module.path ? 'เร็ว ๆ นี้' : module.allowed ? 'พร้อมใช้งาน' : 'ยังไม่ได้รับสิทธิ์'}</Tag>
              <h2>{module.title}</h2><h3>{module.subtitle}</h3>
              <p>{module.description}</p>
              {module.allowed && module.path
                ? <Link to={module.path}><Button type="primary" icon={<ArrowRightOutlined />}>เข้าใช้งาน</Button></Link>
                : <Button disabled>{module.path ? 'ติดต่อผู้ดูแลเพื่อขอสิทธิ์' : 'Coming soon'}</Button>}
            </Card>
          </Col>
        ))}
      </Row>
    </>
  )
}
