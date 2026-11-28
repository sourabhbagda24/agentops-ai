import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const API = process.env.VITE_API_TARGET || 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: { port: 3000, host: '0.0.0.0', proxy: { '/api': API, '/healthz': API, '/readyz': API, '/metrics': API } },
  build: { chunkSizeWarningLimit: 1200 },
})
