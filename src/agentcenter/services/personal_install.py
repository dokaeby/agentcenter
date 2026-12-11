"""Radar -> personal local install, stage 4 (personal consent) — docs/radar-install-v1.json.

The owner of a machine consents to install one imported Skill version into one Skill source
of that machine. The consent replaces administrator approval for this path only; it is not
an approval ledger entry, writes no skill_evidence and never makes a version
service_catalog_eligible. Checks (fail closed):

- server switch AGENTCENTER_PERSONAL_SKILL_INSTALL (default off)
- requester is a user session and machines.owner_user_id == requester (P1)
- source is a reachable source of that machine and in the allowed set (R3)
- latest scan report of the version is completed and matches content_hash + RULE_SET_VERSION;
  failed/timed_out/pending/stale -> blocked; risk high/critical/unknown -> blocked (P2)
- unknown license needs explicit acknowledgment (P3)
- request values (scan_report_id, risk, license_state) equal current server values (CAS)

A consent is valid for 24 hours and single use (bound to one operation in stage 5).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ..store.db import Store
from .conflict_rules import manifest_of
from .rules import RULE_SET_VERSION
from .scanner import scan_report_matches

CONTRACT = "radar-install-v1"
ALLOWED_SOURCES = frozenset({"codex", "claude", "agents"})
BLOCKED_RISKS = frozenset({"high", "critical", "unknown"})
FAILED_SCAN = frozenset({"failed", "timed_out"})
CONSENT_TTL = timedelta(hours=24)
UNKNOWN_LICENSES = frozenset({"", "unverified", "unknown", "noassertion", "none", "other"})


class ConsentError(Exception):
    def __init__(
        self, status: int, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.details = status, code, details or {}


def enabled(settings: Any) -> bool:
    return bool(getattr(settings, "personal_skill_install", False))


def license_state(store: Store, version: dict[str, Any]) -> str:
    """Declared license (manifest first, then asset row) or 'unknown'. Never an approval."""
    value = str(manifest_of(version).get("license") or "").strip()
    if value.lower() in UNKNOWN_LICENSES:
        asset = store.get_asset(str(version.get("asset_id") or "")) or {}
        value = str(asset.get("license") or "").strip()
    return "unknown" if value.lower() in UNKNOWN_LICENSES else value


def package_sha256(version: dict[str, Any]) -> str:
    package = manifest_of(version).get("skill_package")
    value = package.get("package_sha256") if isinstance(package, dict) else None
    return value if isinstance(value, str) else ""


def _now() -> datetime:
    return datetime.now(UTC)


def review_state(store: Store, organization_id: str, version_id: str) -> dict[str, Any]:
    """Current server values the consent must match (also shown on the consent screen)."""
    version = store.get_asset_version(version_id)
    asset = store.get_asset(str((version or {}).get("asset_id") or "")) if version else None
    if (
        not version
        or not asset
        or str(asset.get("organization_id") or "") != organization_id
    ):
        raise ConsentError(404, "not_found", "asset version not found")
    if str(asset.get("asset_type") or "").lower() != "skill":
        raise ConsentError(409, "not_a_skill", "asset version is not a Skill")
    digest = package_sha256(version)
    if not digest:
        raise ConsentError(409, "package_unavailable", "version has no Skill package digest")
    reports = store.list_scan_reports(organization_id, asset_version_id=version_id, limit=1)
    report = reports[0] if reports else None
    return {
        "version": version,
        "package_sha256": digest,
        "report": report,
        "license_state": license_state(store, version),
    }


def _check_scan(state: dict[str, Any]) -> dict[str, Any]:
    report = state["report"]
    if report is None:
        raise ConsentError(409, "scan_required", "no static scan for this version")
    status = str(report.get("status") or "")
    if status in FAILED_SCAN:
        raise ConsentError(409, "scan_failed", "static scan failed; install is blocked",
                           {"scan_report_id": report.get("id"), "scan_status": status})
    if status != "completed":
        raise ConsentError(409, "scan_pending", "static scan has not completed",
                           {"scan_report_id": report.get("id"), "scan_status": status})
    if not scan_report_matches(
        report,
        content_hash=str(state["version"].get("content_hash") or ""),
        rule_version=RULE_SET_VERSION,
    ):
        raise ConsentError(409, "scan_stale", "scan does not match current content or rules",
                           {"scan_report_id": report.get("id")})
    risk = str(report.get("risk") or "unknown")
    if risk in BLOCKED_RISKS:
        raise ConsentError(409, "risk_blocked", "scan risk blocks personal install",
                           {"scan_report_id": report.get("id"), "risk": risk})
    return report


def create_consent(
    store: Store,
    settings: Any,
    *,
    organization_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if not enabled(settings):
        raise ConsentError(403, "personal_install_disabled", "personal install is not enabled")
    if not user_id:
        raise ConsentError(403, "user_session_required", "a signed-in user must consent")
    version_id = payload.get("asset_version_id")
    machine_id = payload.get("machine_id")
    source_id = payload.get("skill_source_id")
    consent = payload.get("consent")
    for field, value in (("asset_version_id", version_id), ("machine_id", machine_id),
                         ("skill_source_id", source_id)):
        if not isinstance(value, str) or not value or len(value) > 200:
            raise ConsentError(422, "validation_failed", f"{field} is required", {"field": field})
    if not isinstance(consent, dict) or consent.get("acknowledged") is not True:
        raise ConsentError(422, "consent_required", "explicit acknowledgment is required",
                           {"field": "consent.acknowledged"})

    machine = store.get_machine(str(machine_id))
    if not machine or str(machine.get("organization_id") or "") != organization_id:
        raise ConsentError(404, "not_found", "machine not found")
    owner = str(machine.get("owner_user_id") or "")
    if not owner:
        raise ConsentError(409, "machine_owner_unassigned", "machine has no owner")
    if owner != user_id:
        raise ConsentError(403, "not_machine_owner", "only the machine owner can install")

    if source_id not in ALLOWED_SOURCES:
        raise ConsentError(422, "source_not_allowed", "source is not an allowed install target",
                           {"allowed": sorted(ALLOWED_SOURCES)})
    sources = store.list_skill_sources(organization_id, machine_id=str(machine_id))
    if not any(s.get("source_id") == source_id and int(s.get("reachable") or 0)
               for s in sources):
        raise ConsentError(409, "source_unavailable", "source is not reachable on this machine")

    state = review_state(store, organization_id, str(version_id))
    report = _check_scan(state)
    current = {
        "scan_report_id": str(report.get("id") or ""),
        "risk": str(report.get("risk") or ""),
        "license_state": state["license_state"],
    }
    if any(consent.get(k) != v for k, v in current.items()):
        raise ConsentError(409, "consent_stale", "consent does not match current review state",
                           {"current": current})
    if state["license_state"] == "unknown" and consent.get("license_acknowledged") is not True:
        raise ConsentError(422, "license_ack_required",
                           "unknown license needs explicit acknowledgment",
                           {"field": "consent.license_acknowledged"})

    now = _now()
    return store.create_personal_install_consent(
        organization_id=organization_id,
        user_id=user_id,
        machine_id=machine_id,
        skill_source_id=source_id,
        asset_version_id=version_id,
        package_sha256=state["package_sha256"],
        scan_report_id=current["scan_report_id"],
        risk=current["risk"],
        completeness=str(report.get("completeness") or "unknown"),
        license_state=current["license_state"],
        acknowledged_at=now.isoformat(),
        expires_at=(now + CONSENT_TTL).isoformat(),
    )


def consent_state(row: dict[str, Any]) -> str:
    if row.get("operation_id"):
        return "used"
    try:
        expires = datetime.fromisoformat(str(row.get("expires_at")))
    except ValueError:
        return "expired"
    return "valid" if _now() < expires else "expired"


def consent_json(row: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id", "machine_id", "skill_source_id", "asset_version_id", "package_sha256",
        "scan_report_id", "risk", "completeness", "license_state", "acknowledged_at",
        "expires_at", "created_at",
    )
    out: dict[str, Any] = {k: row.get(k) for k in keys}
    out["contract"] = CONTRACT
    out["operation_id"] = row.get("operation_id") or None
    out["state"] = consent_state(row)
    out["basis"] = "personal_install"
    out["service_catalog_eligible"] = False
    return out
