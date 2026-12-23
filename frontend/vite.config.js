import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// recharts and the packages only it uses.
const CHART_PACKAGES = /^(recharts|recharts-scale|react-smooth|react-transition-group|react-is|victory-vendor|d3-[a-z-]+|internmap|decimal\.js-light|fast-equals|eventemitter3|lodash|clsx|tiny-invariant|prop-types|dom-helpers|@babel[\\/]runtime)$/;

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        // By package directory, not by entry name: with the object form React itself landed in the recharts chunk, so the entry imported
        // the whole chart library at start-up and lazyCharts.jsx deferred nothing. The bundler's CommonJS and preload helpers are shared
        // by every chunk, so they live with React.
        manualChunks(id) {
          if (id.includes('commonjsHelpers') || id.includes('vite/preload-helper')) return 'react';
          const pkg = /[\\/]node_modules[\\/]((?:@[^\\/]+[\\/])?[^\\/]+)/.exec(id)?.[1];
          if (!pkg) return undefined;
          if (pkg === 'react' || pkg === 'react-dom' || pkg === 'scheduler') return 'react';
          if (pkg === 'lucide-react') return 'icons';
          if (pkg === 'three') return 'three';
          if (CHART_PACKAGES.test(pkg)) return 'charts';
          return undefined;
        },
      },
    },
    chunkSizeWarningLimit: 2500,   // the Monaco editor is lazy-loaded and is the one intentionally large chunk
  },
  server: {
    host: process.env.TORQVA_FRONTEND_BIND || '127.0.0.1',     // loopback unless a bind is asked for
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
    // Each test file runs in its own jsdom. Pre-bundling the large libraries once means a file loads one module for each instead of
    // resolving and evaluating hundreds of files again.
    deps: {
      optimizer: {
        web: {
          enabled: true,
          include: ['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime', 'react/jsx-dev-runtime', '@testing-library/react', '@testing-library/jest-dom', 'recharts', 'lucide-react'],
        },
      },
    },
  },
});
