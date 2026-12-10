import { fileURLToPath, URL } from "node:url";

import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// https://vite.dev/config/
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    // VITE_HOST=0.0.0.0 时监听全部网卡（局域网可访问）；默认仅 localhost。
    host: process.env.VITE_HOST,
    port: 5173,
    proxy: {
      // 开发期代理：前端同源访问 /api，避免 CORS；生产用反向代理实现同样效果。
      // 后端地址可用 BACKEND_URL 覆盖（默认 8000）。代理在后端所在机器上执行，
      // 因此局域网客户端经此访问时无需关心后端真实地址。
      "/api": {
        target: process.env.BACKEND_URL ?? "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  preview: {
    // npm run build 后的本地/局域网预览同样走代理，无需 nginx。
    host: process.env.VITE_HOST,
    port: 4173,
    proxy: {
      "/api": {
        target: process.env.BACKEND_URL ?? "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
