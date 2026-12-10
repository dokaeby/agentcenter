import { Buffer } from "node:buffer";
import type { ClientRequest, IncomingMessage, ServerResponse } from "node:http";

/** Only this exact collector read is exempt from the local preview write barrier. */
export function isTrashListRequest(value: unknown): boolean {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const body = value as Record<string, unknown>;
  if (Object.keys(body).length !== 3 || body.op !== "list_trash") return false;
  const identifier = (id: unknown) => typeof id === "string" && id.length > 0 && id.length <= 512
    && id.trim() === id && !/[\u0000-\u001f\u007f]/.test(id);
  if (!identifier(body.machine_id) || !body.payload || typeof body.payload !== "object" || Array.isArray(body.payload)) return false;
  const payload = body.payload as Record<string, unknown>;
  return Object.keys(payload).length === 1 && identifier(payload.source_id);
}

export function createLocalApiGuard() {
  // Stream is consumed for validation, then the exact validated bytes are replayed to the proxy.
  const bodies = new WeakMap<IncomingMessage, Buffer>();
  return {
    middleware(request: IncomingMessage, response: ServerResponse, next: () => void) {
      if (!(request.url ?? "").startsWith("/api")) return next();
      const oidc = /^\/api\/v1\/auth\/oidc\//.test(request.url ?? "");
      if (!oidc && ["GET", "HEAD", "OPTIONS"].includes(request.method ?? "")) return next();
      const deny = () => {
        if (response.writableEnded || response.destroyed) return;
        response.statusCode = oidc ? 401 : 403;
        response.setHeader("Content-Type", "application/json");
        response.end(JSON.stringify({ error: {
          code: oidc ? "dev_session_required" : "dev_read_only",
          message: oidc ? "Configure the private development session to view live data."
            : "Only explicit list_trash reads are allowed; live API changes are disabled in this local preview.",
        } }));
      };
      if (oidc || request.method !== "POST" || request.url !== "/api/v1/skills/ops"
        || !/^application\/json(?:\s*;.*)?$/i.test(request.headers["content-type"] ?? "")
        || (request.headers["content-encoding"] && request.headers["content-encoding"] !== "identity")) return deny();
      const chunks: Buffer[] = [];
      let size = 0;
      const cleanup = () => {
        clearTimeout(timer); request.off("data", data); request.off("end", end);
        request.off("error", fail); request.off("aborted", fail);
      };
      const fail = () => { cleanup(); deny(); request.resume(); };
      const data = (chunk: Buffer | string) => {
        const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
        size += bytes.length;
        if (size > 8192) { fail(); return; }
        chunks.push(bytes);
      };
      const end = () => {
        cleanup();
        const body = Buffer.concat(chunks);
        try { if (!isTrashListRequest(JSON.parse(body.toString("utf8")))) return deny(); }
        catch { return deny(); }
        bodies.set(request, body); next();
      };
      const timer = setTimeout(fail, 5000); timer.unref();
      request.on("data", data); request.once("end", end); request.once("error", fail); request.once("aborted", fail);
    },
    forward(outgoing: ClientRequest, incoming: IncomingMessage) {
      const body = bodies.get(incoming);
      if (!body) return;
      bodies.delete(incoming);
      outgoing.removeHeader("transfer-encoding"); outgoing.setHeader("content-length", body.length);
      outgoing.write(body);
      // http-proxy pipes the ended IncomingMessage and ends the outgoing request itself.
    },
  };
}
