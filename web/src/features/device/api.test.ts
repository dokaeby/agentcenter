import { describe, expect, it } from "vitest";

import { loginHref } from "./api";

describe("loginHref", () => {
  it("keeps the device code in the post-login hash route", () => {
    expect(loginHref("ABCD-2345")).toBe(
      "/api/v1/auth/oidc/login?next=%23device%3Fcode%3DABCD-2345",
    );
  });
});
