import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // FastAPI가 /app/ 아래 정적 서빙할 때도 동작하도록 상대 경로
  base: "./",
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
    },
  },
  build: { chunkSizeWarningLimit: 900 },
});
