import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react', 'react-dom'],
          icons: ['lucide-react'],
          three: ['three'],
          charts: ['recharts'],
        },
      },
    },
    chunkSizeWarningLimit: 2500,   // the Monaco editor is lazy-loaded and is the one intentionally large chunk
  },
  server: {
    host: process.env.TORQVA_FRONTEND_BIND || '0.0.0.0',
    port: 5173,
    strictPort: true,
    // The browser E2E scripts write many screenshots into e2e-shots/; they are not source, so the dev server does not watch them.
    watch: { ignored: ['**/e2e-shots/**'] },
    proxy: {
      '/api': {
        target: process.env.TORQVA_VITE_PROXY_TARGET || 'http://127.0.0.1:8000',
        changeOrigin: true,
        ws: true,           // the device WebSocket lives under /api/torqva/ws
      },
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/tests/setup.js',
  },
});
