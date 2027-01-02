import { Button, Result } from 'antd'
import { createBrowserRouter, Link, RouterProvider } from 'react-router'
import { RequireLogin, RequirePermission, SessionLoader } from './auth/AuthRoutes'
import { LoginPage } from './auth/LoginPage'
import { wastePermissions, withdrawalPermissions } from './auth/sessionStore'
import { AppLayout } from './components/AppLayout'
import { PortalPage } from './components/PortalPage'
import { UsersPage } from './features/admin/UsersPage'
import { AccountingInvoicesPage } from './features/accounting/AccountingInvoicesPage'
import { AccountingSettingsPage } from './features/accounting/AccountingSettingsPage'
import { DocumentEditsPage } from './features/documentEdits/DocumentEditsPage'
import { FoodCostPage } from './features/foodCost/FoodCostPage'
import { IngredientAdminPage } from './features/ingredients/IngredientAdminPage'
import { MaterialCostPage } from './features/materialCost/MaterialCostPage'
import { OrderTemplatePage } from './features/orderTemplates/OrderTemplatePage'
import { EquipmentRecordsPage } from './features/pnl/EquipmentRecordsPage'
import { EndingMockupImportPage } from './features/pnl/EndingMockupImportPage'
import { PnlReportPage } from './features/pnl/PnlReportPage'
import { RecipeDetailPage } from './features/recipes/RecipeDetailPage'
import { DisplayNamesPage } from './features/recipes/DisplayNamesPage'
import { RecipeImportPage } from './features/recipes/RecipeImportPage'
import { RecipeListPage } from './features/recipes/RecipeListPage'
import { NewVersionPage, VersionPage } from './features/recipes/VersionEditorPage'
import { SetMenuPage } from './features/setMenus/SetMenuPage'
import { ContinuityExclusionsPage } from './features/stockMovement/ContinuityExclusionsPage'
import { DisplayUnitsPage } from './features/stockMovement/DisplayUnitsPage'
import { StockMovementPage } from './features/stockMovement/StockMovementPage'
import { WeeklyOrderMissingBranchesPage } from './features/weeklyOrders/WeeklyOrderMissingBranchesPage'
import { WithdrawalReportPage } from './features/withdrawals/WithdrawalReportPage'
import { WastePage } from './features/waste/WastePage'

function NotFound() {
  return (
    <Result
      status="404"
      title="ไม่พบหน้านี้"
      extra={
        <Link to="/">
          <Button type="primary">กลับหน้า Portal</Button>
        </Link>
      }
    />
  )
}

// A data router is required for useBlocker (unsaved-changes guard in the editor).
const router = createBrowserRouter([
  {
    element: <SessionLoader />,
    children: [
      { path: 'login', element: <LoginPage /> },
      { element: <RequireLogin />, children: [
        { element: <AppLayout />, children: [
          { index: true, element: <PortalPage /> },
          { element: <RequirePermission permission="recipes.view" />, children: [
            { path: 'recipes', element: <RecipeListPage /> },
            { path: 'recipes/:recipeId', element: <RecipeDetailPage /> },
            { path: 'recipe-versions/:versionId', element: <VersionPage /> },
          ] },
          { element: <RequirePermission permission="recipes.edit" />, children: [
            { path: 'recipe-imports', element: <RecipeImportPage /> },
            { path: 'recipes/:recipeId/versions/new', element: <NewVersionPage /> },
          ] },
          { element: <RequirePermission permission="material_cost.view" />, children: [
            { path: 'material-cost', element: <MaterialCostPage /> },
          ] },
          { element: <RequirePermission permission="food_cost.view" />, children: [
            { path: 'food-cost', element: <FoodCostPage /> },
          ] },
          { element: <RequirePermission permission={withdrawalPermissions} />, children: [
            { path: 'withdrawals', element: <WithdrawalReportPage /> },
          ] },
          { element: <RequirePermission permission={wastePermissions} />, children: [
            { path: 'waste', element: <WastePage /> },
          ] },
          { element: <RequirePermission permission="stock_movement.view" />, children: [
            { path: 'stock-movement', element: <StockMovementPage /> },
          ] },
          { element: <RequirePermission permission="pnl.view" />, children: [
            { path: 'pnl', element: <PnlReportPage /> },
          ] },
          { element: <RequirePermission admin />, children: [
            { path: 'recipe-display-names', element: <DisplayNamesPage /> },
            { path: 'set-menus', element: <SetMenuPage /> },
            { path: 'stock-display-units', element: <DisplayUnitsPage /> },
            { path: 'stock-continuity-exclusions', element: <ContinuityExclusionsPage /> },
            { path: 'ingredients', element: <IngredientAdminPage /> },
            { path: 'users', element: <UsersPage /> },
            { path: 'weekly-orders/missing-branches', element: <WeeklyOrderMissingBranchesPage /> },
            { path: 'order-templates', element: <OrderTemplatePage /> },
            { path: 'pnl-equipment', element: <EquipmentRecordsPage /> },
            { path: 'ending-mockup-import', element: <EndingMockupImportPage /> },
            { path: 'document-edits', element: <DocumentEditsPage /> },
            { path: 'accounting-invoices', element: <AccountingInvoicesPage /> },
            { path: 'accounting-settings', element: <AccountingSettingsPage /> },
          ] },
          { path: '*', element: <NotFound /> },
        ] },
      ] },
    ],
  },
])

export default function App() {
  return <RouterProvider router={router} />
}
