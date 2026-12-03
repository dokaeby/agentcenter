import { describe, expect, it } from "vitest";
import type { Asset } from "./api";
import { assetRow } from "./model";

function asset(overrides: Partial<Asset>): Asset {
  return {
    id: "asset-1",
    name: "review-helper",
    provider: "acme",
    license: "MIT",
    description_ko: "코드 리뷰 도우미",
    latest_version: { source_ref: "v1.2.3" },
    ...overrides,
  };
}

describe("assetRow", () => {
  it("maps all five cells in column order", () => {
    expect(assetRow(asset({}))).toEqual([
      "review-helper",
      "acme",
      "v1.2.3",
      "MIT",
      "코드 리뷰 도우미",
    ]);
  });

  it("falls back to dash for empty provider, version source_ref and description", () => {
    const row = assetRow(asset({
      provider: "",
      latest_version: { source_ref: "" },
      description_ko: "",
    }));
    expect(row[1]).toBe("–");
    expect(row[2]).toBe("–");
    expect(row[4]).toBe("–");
  });

  it("falls back to 미확인 for empty license", () => {
    expect(assetRow(asset({ license: "" }))[3]).toBe("미확인");
    expect(assetRow(asset({ license: "Apache-2.0" }))[3]).toBe("Apache-2.0");
  });

  it("handles null latest_version and null description_ko", () => {
    const row = assetRow(asset({ latest_version: null, description_ko: null }));
    expect(row[2]).toBe("–");
    expect(row[4]).toBe("–");
  });

  it("keeps name verbatim even when empty", () => {
    expect(assetRow(asset({ name: "" }))[0]).toBe("");
  });
});
