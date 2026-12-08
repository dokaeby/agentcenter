// Local development preview: place an existing demo session in the browser.
// Bind to loopback only. Never log or include the session token in the URL.
import { readFileSync } from "node:fs";
import { createServer } from "node:http";

const tokenFile = process.argv[2];
if (!tokenFile) {
  console.error("usage: node demo_browser_login.mjs <session-token-file>");
  process.exit(2);
}

const token = readFileSync(tokenFile, "utf8").trim();
if (!/^[A-Za-z0-9_-]{32,}$/.test(token)) {
  console.error("invalid demo session token file");
  process.exit(2);
}

const server = createServer((request, response) => {
  if (request.method !== "GET" || request.url !== "/") {
    response.writeHead(404).end();
    return;
  }
  response.writeHead(302, {
    "Cache-Control": "no-store",
    "Set-Cookie": `agentcenter_session=${token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600`,
    Location: "http://127.0.0.1:8000/app/?demo=0",
  }).end();
});

server.listen(8002, "127.0.0.1", () => {
  console.log("Demo browser entry ready at http://127.0.0.1:8002/");
});
