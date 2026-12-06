/** API 경계 — 401/403은 status가 붙은 에러로 구분해 로그인 안내에 쓴다. */
export async function getJson(path) {
  const res = await fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } });
  if (res.status === 401 || res.status === 403) {
    const err = new Error("unauthorized");
    err.status = res.status;
    throw err;
  }
  if (!res.ok) throw new Error(`${path} -> HTTP ${res.status}`);
  return res.json();
}
