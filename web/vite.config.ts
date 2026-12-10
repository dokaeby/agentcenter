import { defineConfig, loadEnv, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  // Private dev-server configuration only: never expose this as a VITE_* variable.
  const devEnv = loadEnv(mode, process.cwd(), "AGENTCENTER_DEV_");
  const session = devEnv.AGENTCENTER_DEV_SESSION_COOKIE?.trim();
  if (session && !/^[A-Za-z0-9_-]{20,512}$/.test(session)) {
    throw new Error("AGENTCENTER_DEV_SESSION_COOKIE must contain only the session cookie value.");
  }
  const apiProxy: ProxyOptions = {
    target: "https://agentcenter.tail9fdb3c.ts.net",
    changeOrigin: true,
    secure: true,
    configure(proxy) {
      proxy.on("proxyReq", (request) => {
        // Do not forward unrelated localhost cookies to the real server.
        request.removeHeader("cookie");
        if (session) request.setHeader("cookie", `agentcenter_session=${session}`);
      });
      proxy.on("proxyRes", (response) => {
        // The remote session remains server-side, never a localhost browser cookie.
        delete response.headers["set-cookie"];
      });
    },
  };
  return {
    // FastAPI가 /app/ 아래 정적 서빙할 때도 동작하도록 상대 경로
    base: "./",
    server: {
      host: "127.0.0.1",
      // This preview is deliberately read-only even if a UI mutation button is clicked.
      proxy: {
        "/api": apiProxy,
      },
    },
    plugins: [react(), {
      name: "agentcenter-read-only-preview",
      apply: "serve",
      configureServer(server) {
        server.middlewares.use((request, response, next) => {
          if (!(request.url ?? "").startsWith("/api")) return next();
          const oidc = /^\/api\/v1\/auth\/oidc\//.test(request.url ?? "");
          if (!oidc && ["GET", "HEAD", "OPTIONS"].includes(request.method ?? "")) return next();
          response.statusCode = oidc ? 401 : 403;
          response.setHeader("Content-Type", "application/json");
          response.end(JSON.stringify({ error: {
            code: oidc ? "dev_session_required" : "dev_read_only",
            message: oidc ? "Configure the private development session to view live data."
              : "Live API changes are disabled in this local preview.",
          } }));
        });
      },
    }],
    build: { chunkSizeWarningLimit: 900 },
  };
});
