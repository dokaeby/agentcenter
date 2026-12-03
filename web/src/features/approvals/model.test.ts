import { describe, expect, it } from "vitest";
import { ApiError } from "../../api/client";
import type { Approval, OperationListItem } from "../../api/types";
import {
  ACTION_LABEL,
  approvalExpired,
  decisionErrorMessage,
  mergeOperations,
  partitionApprovals,
  scopeTargetCount,
} from "./model";

function makeApproval(overrides: Partial<Approval> = {}): Approval {
  return {
    id: "appr-1",
    organization_id: "org-1",
    operation_id: "op-1",
    purpose: "apply",
    plan_hash: "hash-1",
    expected_version: 3,
    decision: "pending",
    requested_by: "user-1",
    decided_by: "",
    expires_at: "2999-01-01T00:00:00Z",
    decided_at: null,
    scope_snapshot: null,
    created_at: "2024-01-01T00:00:00Z",
    ...overrides,
  };
}

function makeOp(id: string, status = "awaiting_approval"): OperationListItem {
  return {
    id,
    action: "install",
    plan_hash: "hash-1",
    status,
    version: 1,
    created_at: "2024-01-01T00:00:00Z",
  };
}

describe("ACTION_LABEL", () => {
  it("covers apply and rollback", () => {
    expect(ACTION_LABEL.apply).toBe("적용");
    expect(ACTION_LABEL.rollback).toBe("롤백");
  });
});

describe("approvalExpired", () => {
  it("false when expires_at is empty/falsy", () => {
    expect(approvalExpired(makeApproval({ expires_at: "" }))).toBe(false);
  });

  it("false for unparseable expires_at", () => {
    expect(approvalExpired(makeApproval({ expires_at: "not-a-date" }))).toBe(false);
  });

  it("false for future expires_at", () => {
    expect(
      approvalExpired(makeApproval({ expires_at: "2999-01-01T00:00:00Z" })),
    ).toBe(false);
  });

  it("true for past expires_at", () => {
    expect(
      approvalExpired(makeApproval({ expires_at: "2000-01-01T00:00:00Z" })),
    ).toBe(true);
  });

  it("boundary: expires_at equal to now is expired (ts <= now)", () => {
    const now = new Date();
    const a = makeApproval({ expires_at: now.toISOString() });
    // Date.parse가 ms를 잘라내고 now는 실행 시점이 더 뒤이므로 true가 안정적.
    expect(approvalExpired(a)).toBe(true);
  });

  it("just-future timestamp is not expired", () => {
    const a = makeApproval({
      expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    expect(approvalExpired(a)).toBe(false);
  });
});

describe("scopeTargetCount", () => {
  it("null when scope_snapshot is null", () => {
    expect(scopeTargetCount(makeApproval({ scope_snapshot: null }))).toBeNull();
  });

  it("null when targets field is missing", () => {
    expect(
      scopeTargetCount(makeApproval({ scope_snapshot: { action: "install" } })),
    ).toBeNull();
  });

  it("null when targets is not an array", () => {
    expect(
      scopeTargetCount(
        makeApproval({ scope_snapshot: { targets: "oops" as never } }),
      ),
    ).toBeNull();
  });

  it("returns targets length", () => {
    expect(
      scopeTargetCount(
        makeApproval({
          scope_snapshot: {
            targets: [
              { machine_id: "m1" },
              { machine_id: "m2" },
              { machine_id: "m3" },
            ],
          },
        }),
      ),
    ).toBe(3);
  });

  it("empty targets array -> 0", () => {
    expect(
      scopeTargetCount(makeApproval({ scope_snapshot: { targets: [] } })),
    ).toBe(0);
  });
});

describe("mergeOperations", () => {
  it("concatenates both lists", () => {
    const ops = [makeOp("a"), makeOp("b")];
    const rb = [makeOp("c", "rollback_pending")];
    expect(mergeOperations(ops, rb).map((o) => o.id)).toEqual(["a", "b", "c"]);
  });

  it("dedupes by id keeping first occurrence", () => {
    const ops = [makeOp("dup", "awaiting_approval")];
    const rb = [makeOp("dup", "rollback_pending")];
    const merged = mergeOperations(ops, rb);
    expect(merged).toHaveLength(1);
    expect(merged[0].status).toBe("awaiting_approval");
  });

  it("handles empty inputs", () => {
    expect(mergeOperations([], [])).toEqual([]);
    expect(mergeOperations([makeOp("x")], []).map((o) => o.id)).toEqual(["x"]);
    expect(mergeOperations([], [makeOp("y")]).map((o) => o.id)).toEqual(["y"]);
  });
});

describe("partitionApprovals", () => {
  const past = "2000-01-01T00:00:00Z";
  const future = "2999-01-01T00:00:00Z";

  it("partitions into pending/actionable/expiredPending/decided", () => {
    const approvals = [
      makeApproval({ id: "ok", decision: "pending", expires_at: future }),
      makeApproval({ id: "exp", decision: "pending", expires_at: past }),
      makeApproval({ id: "app", decision: "approved", expires_at: future }),
      makeApproval({ id: "rej", decision: "rejected", expires_at: past }),
    ];
    const p = partitionApprovals(approvals);
    expect(p.pending.map((a) => a.id)).toEqual(["ok", "exp"]);
    expect(p.actionable.map((a) => a.id)).toEqual(["ok"]);
    expect(p.expiredPending.map((a) => a.id)).toEqual(["exp"]);
    expect(p.decided.map((a) => a.id)).toEqual(["app", "rej"]);
  });

  it("decided approvals are never expiredPending even if past expiry", () => {
    const approvals = [makeApproval({ decision: "approved", expires_at: past })];
    const p = partitionApprovals(approvals);
    expect(p.expiredPending).toEqual([]);
    expect(p.pending).toEqual([]);
    expect(p.decided).toHaveLength(1);
  });

  it("empty list -> all buckets empty", () => {
    const p = partitionApprovals([]);
    expect(p.pending).toEqual([]);
    expect(p.actionable).toEqual([]);
    expect(p.expiredPending).toEqual([]);
    expect(p.decided).toEqual([]);
  });

  it("pending with missing expires_at is actionable", () => {
    const p = partitionApprovals([makeApproval({ expires_at: "" })]);
    expect(p.actionable).toHaveLength(1);
    expect(p.expiredPending).toHaveLength(0);
  });
});

describe("decisionErrorMessage", () => {
  it("maps ApiError statuses to contextual messages", () => {
    expect(decisionErrorMessage(new ApiError(409, "x"))).toMatchObject({
      kind: "conflict",
      status: 409,
    });
    expect(decisionErrorMessage(new ApiError(409, "x")).text).toContain("승인");
    expect(decisionErrorMessage(new ApiError(403, "x")).text).toContain("approver");
    expect(decisionErrorMessage(new ApiError(401, "x")).text).toContain("로그인");
    expect(decisionErrorMessage(new ApiError(422, "x")).text).toContain("422");
    // decisionErrorMessage에는 notFound 텍스트가 없어 404는 fallback.
    expect(decisionErrorMessage(new ApiError(404, "x")).text).toContain(
      "처리하지 못했습니다",
    );
    expect(decisionErrorMessage(new ApiError(500, "x")).text).toContain(
      "처리하지 못했습니다",
    );
  });

  it("non-ApiError -> fallback", () => {
    const info = decisionErrorMessage(new Error("boom"));
    expect(info.status).toBe(0);
    expect(info.text).toContain("처리하지 못했습니다");
    expect(decisionErrorMessage(undefined).text).toContain("처리하지 못했습니다");
  });
});
