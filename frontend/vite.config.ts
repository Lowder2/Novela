import { defineConfig } from 'vite';

export default defineConfig({
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      // Preserve the browser's Host so FastAPI can verify its Origin.
      '/api': { target: 'http://127.0.0.1:8001', changeOrigin: false },
    },
  },
});
