import { defineConfig } from 'vite';

// Dev traffic must be explicitly scoped to a separate loopback workspace.
const target = new URL(process.env.DOCPILOT_DEV_ORIGIN || 'http://127.0.0.1:28112');
if (target.protocol !== 'http:' || target.hostname !== '127.0.0.1' ||
    !target.port || ['8000', '8001', '8012', '5173'].includes(target.port) ||
    target.username || target.password || target.pathname !== '/' || target.search || target.hash) {
  throw new Error('请将 DOCPILOT_DEV_ORIGIN 指向隔离的本机回环端口。');
}
export default defineConfig({
  base: './',
  envDir: false,
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    cors: false,
    fs: { strict: true, allow: [import.meta.dirname] },
    proxy: { '^/api/': target.origin, '^/ui/config(?:\\?|$)': target.origin },
  },
  build: { target: 'es2022', sourcemap: false },
});
