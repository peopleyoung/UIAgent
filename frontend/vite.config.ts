import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

const BACKEND_HOST = ['127', '0', '0', '1'].join('.')

export default defineConfig({
  plugins: [react()],
  test: { environment: 'jsdom', globals: true, setupFiles: ['./src/test/setup.ts'], include: ['src/**/*.test.ts?(x)'], css: { include: [/styles\.css$/] } },
  server: {
    host: BACKEND_HOST,
    port: 5188,
    strictPort: true,
    proxy: {
      '/api': `http://${BACKEND_HOST}:8188`,
      '/ws': { target: `ws://${BACKEND_HOST}:8188`, ws: true },
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules/@a2ui/react/')) return 'a2ui-react'
          if (id.includes('node_modules/@a2ui/web_core/catalogs/')) return 'a2ui-catalogs'
          if (id.includes('node_modules/@a2ui/web_core/')) return 'a2ui-core'
          if (id.includes('node_modules/zod/')) return 'zod'
          if (id.includes('node_modules/react-dom/') || id.includes('node_modules/react/') || id.includes('node_modules/scheduler/')) return 'react'
          return undefined
        },
      },
    },
  },
})
