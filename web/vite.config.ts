import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The dev server answers this machine only: whoever reaches it reads the source, and once could run commands here (GHSA-p4f5-76q4-ffq7). When a phone has to
// open the page: `npm run dev -- --host`, for as long as that takes.
// 5193 is PhotonEntry's dev port: the sister products' dev servers use 5175, 5176 and 5180-5183, so none collide.
export default defineConfig({
  plugins: [react()],
  server: { port: 5193, strictPort: true },
})
