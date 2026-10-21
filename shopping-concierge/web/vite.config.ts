import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The API serves the built bundle from ``web/dist`` at ``/``, so asset URLs are
// absolute. In development the two run as separate processes and every ``/api`` call is
// proxied to the Python server — same-origin in both cases, which keeps the fetch code
// identical and means CORS is never in the path.
//
// Port 5174 and API 8098, one above Travel's, so both solutions can run side by side.
// Two demos that cannot be open at once are two demos nobody compares.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: 'dist',
    sourcemap: true,
    chunkSizeWarningLimit: 900,
  },
  server: {
    port: 5174,
    proxy: {
      '/api': {
        target: process.env.AC_API_ORIGIN ?? 'http://127.0.0.1:8098',
        changeOrigin: true,
        // Server-sent events die behind a buffering proxy. Vite's default is fine for
        // JSON and silently wrong for the stream, which is the part worth demoing.
        ws: false,
      },
    },
  },
})
