import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development the backend runs on :5002; API, uploads and Socket.IO are proxied.
// Hosted build: npm run build -- --base=/static/sos/
export default defineConfig({
  plugins: [react()],
  base: process.env.VITE_BASE || '/',
  server: {
    port: 5175,
    strictPort: true,
    proxy: {
      '/api': 'http://127.0.0.1:5002',
      '/socket.io': { target: 'http://127.0.0.1:5002', ws: true },
    },
  },
})
