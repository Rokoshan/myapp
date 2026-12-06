import { Button, Result } from 'antd'
import { createBrowserRouter, Link, Navigate, RouterProvider } from 'react-router'
import { AppLayout } from './components/AppLayout'
import { RecipeDetailPage } from './features/recipes/RecipeDetailPage'
import { RecipeImportPage } from './features/recipes/RecipeImportPage'
import { RecipeListPage } from './features/recipes/RecipeListPage'
import { NewVersionPage, VersionPage } from './features/recipes/VersionEditorPage'

function NotFound() {
  return (
    <Result
      status="404"
      title="ไม่พบหน้านี้"
      extra={
        <Link to="/recipes">
          <Button type="primary">กลับหน้าสูตรอาหาร</Button>
        </Link>
      }
    />
  )
}

// A data router is required for useBlocker (unsaved-changes guard in the editor).
const router = createBrowserRouter([
  {
    element: <AppLayout />,
    children: [
      { index: true, element: <Navigate to="/recipes" replace /> },
      { path: 'recipes', element: <RecipeListPage /> },
      { path: 'recipe-imports', element: <RecipeImportPage /> },
      { path: 'recipes/:recipeId', element: <RecipeDetailPage /> },
      { path: 'recipes/:recipeId/versions/new', element: <NewVersionPage /> },
      { path: 'recipe-versions/:versionId', element: <VersionPage /> },
      { path: '*', element: <NotFound /> },
    ],
  },
])

export default function App() {
  return <RouterProvider router={router} />
}
