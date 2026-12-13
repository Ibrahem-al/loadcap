import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Paths served by the coordinator. In dev (`npm run dev`), they are proxied to the coordinator with
// changeOrigin so the Host header matches what it accepts. Start the coordinator with LOADCAP_DEV=1.
const API = ['/state', '/stream', '/jobs', '/sessions', '/pause-all', '/resume-all',
  '/settings', '/publish', '/health', '/api'];
const target = `http://127.0.0.1:${process.env.LOADCAP_PORT || 7777}`;

export default defineConfig({
  plugins: [react()],
  base: process.env.VITE_PUBLIC ? './' : '/',
  // the local build lands inside the Python package, so the wheel ships it
  build: { sourcemap: false, outDir: '../loadcap/dashboard', emptyOutDir: true },
  server: {
    proxy: Object.fromEntries(API.map((p) => [p, { target, changeOrigin: true }])),
  },
});
