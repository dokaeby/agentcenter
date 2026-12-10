import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // FastAPI가 /app/ 아래 정적 서빙할 때도 동작하도록 상대 경로
  base: "./",
  server: {
    proxy: {
      // Coolify proxy(:80)가 Host 헤더로 앱을 라우팅 — 도메인 Host를 넘겨야
      // /api 요청이 agentcenter 앱에 도달한다 (localhost:8000은 Coolify UI).
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        headers: { Host: "agentcenter.tail9fdb3c.ts.net" },
      },
      "/health": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        headers: { Host: "agentcenter.tail9fdb3c.ts.net" },
      },
    },
  },
  build: { chunkSizeWarningLimit: 900 },
});
