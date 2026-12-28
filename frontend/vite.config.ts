import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    // 保留原始 Host 头，避免 Vite 字符串简写代理默认启用 changeOrigin: true 导致刷新/登出 CSRF 来源校验误报 403。
    proxy: {
      "/api": {
        target: "http://127.0.0.1:7920",
        changeOrigin: false,
      },
    },
  },
});
