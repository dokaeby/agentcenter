"""Fail-closed service registration contract. Import is evidence intake only."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .conflict_rules import manifest_of
from .skill_evidence import evidence_states, latest_records
from .skill_package import valid_package_metadata

CONTRACT_VERSION = "skill-registration-v2"
INSTALL_OPS = frozenset({"install_git", "upload"})
APPROVAL_SCOPE = "catalog"
APPROVAL_MAX_DAYS = 30
# Only approvals that explicitly name the v2 contract count; earlier approval records are
# never converted or backfilled and cannot publish by themselves.
APPROVAL_METADATA = {"scope": APPROVAL_SCOPE, "contract": CONTRACT_VERSION}
PUBLICATION_ENV = "AGENTCENTER_SKILL_PUBLICATION_V2"


def publication_enabled() -> bool:
    """Off unless the deployment explicitly opts in after team approval."""
    return os.environ.get(PUBLICATION_ENV, "").strip() == "1"


def registration_status(
    version: dict[str, Any] | None = None,
    *,
    scan_report: dict[str, Any] | None = None,
    source_link: dict[str, Any] | None = None,
    evidence_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Never trust upstream eligibility flags or treat declared licenses as approval.

    shortcut: publication stays disabled until a reviewed durable approval/report
    binding is implemented; scans or manifest flags alone cannot enable service use.
    """
    version = version or {}
    raw = version.get("manifest") or {}
    try:
        manifest = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        manifest = {}
    if not isinstance(manifest, dict):
        manifest = {}
    package = manifest.get("skill_package")
    reasons = [
        "service_approval_unavailable",
        "security_review_required",
        "license_review_required",
    ]
    package_valid = valid_package_metadata(package)
    if not package_valid:
        reasons.append("package_integrity_unverified")
    commit_declared = bool(re.fullmatch(r"[0-9a-fA-F]{40}", str(version.get("source_ref") or "")))
    if not commit_declared:
        reasons.append("full_commit_required")
    reasons.append("source_provenance_unverified")
    from .rules import RULE_SET_VERSION
    from .scanner import is_auto_apply_safe, scan_report_matches

    scan_matches = bool(
        scan_report
        and scan_report.get("asset_version_id") == version.get("id")
        and version.get("content_hash")
        and scan_report_matches(
            scan_report,
            content_hash=version["content_hash"],
            rule_version=RULE_SET_VERSION,
        )
    )
    low = bool(scan_matches and is_auto_apply_safe(scan_report))
    link_matches = bool(
        source_link
        and source_link.get("asset_version_id") == version.get("id")
        and package_valid
        and source_link.get("package_sha256") == package["package_sha256"]
        and str(source_link.get("commit_sha") or "").lower()
        == str(version.get("source_ref") or "").lower()
    )
    checks = [
        {
            "id": "package_integrity",
            "status": "recorded_inventory_consistent" if package_valid else "unverified",
        },
        {
            "id": "source_commit",
            "status": "declared_not_verified" if commit_declared else "missing",
        },
        {
            "id": "radar_link",
            "status": "operator_linked_not_verified" if link_matches else "unavailable",
        },
        {
            "id": "security",
            "status": "matching_static_report_not_approval" if low else "review_required",
            "evidence_id": scan_report.get("id") if scan_report else None,
        },
        {"id": "license", "status": "review_required"},
        {"id": "service_approval", "status": "unavailable"},
    ]
    states = evidence_states(version, evidence_records or [])
    approved = {kind for kind, row in states.items() if row["state"] == "approved"}
    satisfied = {
        "source": "source" in approved
        and link_matches
        and states["source"]["link_id"] == source_link.get("id"),
        "security": "security" in approved
        and low
        and states["security"]["scan_report_id"] == scan_report.get("id"),
        "license": "license" in approved,
        "approval": "approval" in approved,
    }
    for kind, reason in (
        ("source", "source_provenance_unverified"),
        ("security", "security_review_required"),
        ("license", "license_review_required"),
        ("approval", "service_approval_unavailable"),
    ):
        if satisfied[kind]:
            reasons.remove(reason)
    structural = package_valid and commit_declared
    prerequisites = structural and all(satisfied[k] for k in ("source", "security", "license"))
    # Derived, never stored: any stale/expired/rejected/missing record falls back to blocked.
    candidate = bool(prerequisites and satisfied["approval"] and _approval_in_scope(states))
    eligible = candidate and publication_enabled()
    if eligible:
        state = "approved"
    else:
        reasons.append("service_publication_disabled")
        state = "review_ready" if prerequisites else "blocked"
        if candidate:
            reasons.append("publication_policy_disabled")
        elif prerequisites and satisfied["approval"]:
            reasons.append("approval_scope_invalid")
    for check in checks:
        kind = {"source_commit": "source", "service_approval": "approval"}.get(
            check["id"], check["id"]
        )
        if satisfied.get(kind):
            check["status"] = (
                "approved_for_publication"
                if kind == "approval" and eligible
                else "review_record_approved_not_publication"
            )
            check["review_record_id"] = states[kind]["record_id"]
    return {
        "contract_version": CONTRACT_VERSION,
        "service_catalog_eligible": eligible,
        "registration_state": state,
        "registration_block_reasons": reasons,
        "registration_checks": checks,
        "evidence_scope": "stored_metadata_not_rescanned",
        "review_evidence": states,
        "review_readiness": "approved_publishable"
        if eligible
        else "review_records_complete_not_publishable"
        if structural and all(satisfied.values())
        else "missing_or_invalid_evidence",
        "missing_review_conditions": [
            reason for reason in reasons if reason != "service_publication_disabled"
        ],
    }


def _approval_in_scope(states: dict[str, Any]) -> bool:
    row = states.get("approval") or {}
    return (row.get("scope"), row.get("contract")) == (APPROVAL_SCOPE, CONTRACT_VERSION)


class InstallBlocked(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.details = status, code, details or {}


def verify_install_authorization(
    store: Any,
    organization_id: str,
    command: dict[str, Any],
    *,
    package_sha256: str | None = None,
    require_hash: bool = False,
) -> None:
    """Fail closed for new Skill installs; never touches already installed Skills.

    Re-derives approval from current evidence. With require_hash (immediately before the
    local write) the connector-computed package hash must equal the approved package."""
    if str(command.get("action") or "") != "install":
        return
    blocked = InstallBlocked(
        403, "skill_registration_blocked", "Skill service approval is required"
    )
    try:
        target = store.get_operation_target(str(command.get("operation_target_id") or ""))
        op = store.get_change_operation(str((target or {}).get("operation_id") or ""))
        version = store.get_asset_version(str((op or {}).get("asset_version_id") or ""))
        asset = store.get_asset(str((version or {}).get("asset_id") or ""))
    except Exception as e:  # approval cannot be verified -> block
        raise blocked from e
    if not (target and op and version and asset):
        raise blocked
    if str(asset.get("asset_type") or "").lower() != "skill":
        return
    if (
        str(op.get("organization_id") or "") != organization_id
        or str(asset.get("organization_id") or "") != organization_id
    ):
        raise blocked
    status = evaluate_version(store, organization_id, version)
    if not status["service_catalog_eligible"]:
        blocked.details = status
        raise blocked
    if require_hash:
        package = manifest_of(version).get("skill_package")
        expected = package.get("package_sha256") if isinstance(package, dict) else None
        if not package_sha256 or not expected or package_sha256 != expected:
            raise InstallBlocked(
                409, "package_hash_mismatch", "package hash does not match the approved package"
            )


def evaluate_version(store: Any, organization_id: str, version: dict[str, Any]) -> dict[str, Any]:
    """Store-backed status for one version using the newest report/link and latest evidence."""
    version_id = str(version.get("id") or "")
    reports = store.list_scan_reports(organization_id, asset_version_id=version_id, limit=1)
    links = store.list_skill_review_links(organization_id, asset_version_id=version_id, limit=1)
    return registration_status(
        version,
        scan_report=reports[0] if reports else None,
        source_link=links[0] if links else None,
        evidence_records=latest_records(store, organization_id, version_id),
    )
