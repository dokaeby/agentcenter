import { PassThrough } from "node:stream";
import type { ClientRequest, IncomingMessage, ServerResponse } from "node:http";
import { expect, it, vi } from "vitest";
import { createLocalApiGuard, isTrashListRequest } from "./live-api-guard";

const allowed = { op: "list_trash", machine_id: "pc1", payload: { source_id: "claude" } };
function request(body: string, options: { method?: string; url?: string; type?: string; encoding?: string } = {}) {
  const stream = new PassThrough();
  const incoming = Object.assign(stream, { method: options.method ?? "POST", url: options.url ?? "/api/v1/skills/ops",
    headers: { "content-type": options.type ?? "application/json", ...(options.encoding ? { "content-encoding": options.encoding } : {}) } }) as unknown as IncomingMessage;
  const guard = createLocalApiGuard();
  const next = vi.fn();
  let denied = "";
  const response = { writableEnded: false, destroyed: false, statusCode: 200, setHeader: vi.fn(),
    end(value: string) { denied = value; this.writableEnded = true; } };
  const completed = new Promise<void>((resolve) => {
    const end = response.end.bind(response);
    response.end = (value: string) => { end(value); resolve(); };
    guard.middleware(incoming, response as unknown as ServerResponse, () => { next(); resolve(); });
  });
  stream.end(body);
  return { completed, guard, incoming, next, response, denied: () => denied };
}

it("permits only the exact list_trash schema, not any other op or extra payload", () => {
  expect(isTrashListRequest(allowed)).toBe(true);
  for (const op of ["install", "install_git", "upload", "uninstall", "restore", "purge_trash", "recovery_status", "set_enabled", "write_file"]) {
    expect(isTrashListRequest({ ...allowed, op })).toBe(false);
  }
  for (const value of [null, [], {}, { ...allowed, confirmed: true }, { ...allowed, machine_id: "" },
    { ...allowed, payload: { source_id: "claude", confirmed: true } }, { ...allowed, payload: [] }]) expect(isTrashListRequest(value)).toBe(false);
});

it("forwards one explicit list request with the original validated bytes and correct length", async () => {
  const body = JSON.stringify(allowed);
  const state = request(body); await state.completed;
  expect(state.next).toHaveBeenCalledTimes(1);
  const outgoing = { removeHeader: vi.fn(), setHeader: vi.fn(), write: vi.fn() };
  state.guard.forward(outgoing as unknown as ClientRequest, state.incoming);
  expect(outgoing.write).toHaveBeenCalledTimes(1);
  expect(outgoing.write.mock.calls[0][0].toString()).toBe(body);
  expect(outgoing.setHeader).toHaveBeenCalledWith("content-length", Buffer.byteLength(body));
  expect(outgoing.removeHeader).toHaveBeenCalledWith("transfer-encoding");
  state.guard.forward(outgoing as unknown as ClientRequest, state.incoming);
  expect(outgoing.write).toHaveBeenCalledTimes(1);
});

it("rejects malformed, oversized, encoded, wrong-route or non-JSON POSTs without forwarding", async () => {
  const cases = [request("{"), request("x".repeat(8193)), request(JSON.stringify(allowed), { type: "text/plain" }),
    request(JSON.stringify(allowed), { encoding: "gzip" }), request(JSON.stringify(allowed), { url: "/api/v1/skills/ops?op=list_trash" }),
    request(JSON.stringify(allowed), { url: "/api/v1/operations" }), request(JSON.stringify(allowed), { method: "DELETE" }),
    request(JSON.stringify({ ...allowed, op: "purge_trash" }))];
  await Promise.all(cases.map((state) => state.completed));
  for (const state of cases) {
    expect(state.next).not.toHaveBeenCalled(); expect(state.response.statusCode).toBe(403);
    expect(state.denied()).toContain("dev_read_only");
    const outgoing = { write: vi.fn() };
    state.guard.forward(outgoing as unknown as ClientRequest, state.incoming);
    expect(outgoing.write).not.toHaveBeenCalled();
  }
});

it("preserves read forwarding and OIDC session protection", async () => {
  const read = request("", { method: "GET", url: "/api/v1/skills" }); await read.completed;
  expect(read.next).toHaveBeenCalledTimes(1);
  const auth = request("", { method: "GET", url: "/api/v1/auth/oidc/login" }); await auth.completed;
  expect(auth.response.statusCode).toBe(401); expect(auth.next).not.toHaveBeenCalled();
});
