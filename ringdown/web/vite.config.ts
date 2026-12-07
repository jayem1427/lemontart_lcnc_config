import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

// The Python server refuses cross-origin writes, so in dev the proxy presents
// itself as the server's own origin.
const target = process.env.RINGDOWN_SERVER ?? 'http://127.0.0.1:8765';
const sameOrigin = (proxy: any) => {
  proxy.on('proxyReq', (req: any) => req.setHeader('origin', target));
  proxy.on('proxyReqWs', (req: any) => req.setHeader('origin', target));
};

export default defineConfig({
  plugins: [svelte()],
  base: './',
  build: {
    outDir: '../ringdown/server/static',
    emptyOutDir: true,
    target: 'es2020',
    assetsInlineLimit: 0,
    chunkSizeWarningLimit: 600,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target, changeOrigin: true, configure: sameOrigin },
      '/ws': { target, changeOrigin: true, ws: true, configure: sameOrigin },
    },
  },
});
