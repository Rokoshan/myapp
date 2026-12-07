import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // Same paths Nginx proxies in production, so the app uses relative URLs everywhere.
    proxy: {
      '/api': process.env.API_PROXY_TARGET || 'http://127.0.0.1:8000',
      '/admin': process.env.API_PROXY_TARGET || 'http://127.0.0.1:8000',
    },
  },
})
