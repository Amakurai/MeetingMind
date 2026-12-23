import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

const frontendPort = Number(process.env.VITE_PORT) || 15173
const apiTarget = process.env.VITE_API_TARGET || 'http://127.0.0.1:18080'
const wsTarget = apiTarget.replace(/^http/i, 'ws')

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: frontendPort,
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      },
      '/ws': {
        target: wsTarget,
        ws: true,
        changeOrigin: true,
      },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: frontendPort,
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      },
      '/ws': {
        target: wsTarget,
        ws: true,
        changeOrigin: true,
      },
    },
  },
  test: {
    // Admin CRUD tests render several large forms at once; keep the timeout generous
    // enough for parallel CPU-bound suites on slower Windows workstations.
    testTimeout: 15000,
  },
})
