"""assets 라우터 — 자산 카탈로그·import (06_API §3, spec US1).

- GET  /api/v1/assets            — query/type/provider/cursor/limit
                                   (기본 50·최대 200). 조직 자산 + 공개
                                   카탈로그. cursor는 (created_at,id) 키셋.
- GET  /api/v1/assets/{asset_id} — 출처·버전·권한·호환성·README 참조.
                                   다른 조직 자산은 404(존재 비공개).
- POST /api/v1/asset-imports     — {source_url, ref}, operator+,
                                   Idempotency-Key 필수(§1.2). 202 +
                                   job_id + resource_id(완료 시
                                   asset_version_id로 확정).
- GET/POST /api/v1/asset-sources — 허용 출처 조회(operator 읽기 가능,
                                   등록은 operator+). 계약 §3에 경로가
                                   명시되지 않아 설계 결정으로 추가 —
                                   sources 테이블 관리 진입점(T019).

권한: 조회 viewer+, import·출처 등록 operator+ (04 §4 "출처 import는
허용 사용자만", api_key는 operator 취급 — deps.py).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ...services.catalog import (
    AssetImportError,
    asset_extras,
    enqueue_import,
)
from ..deps import principal_id, require_org
from ..idempotency import IdempotencyGuard
from ..pagination import cursor_decode, next_cursor

_LIMIT_DEFAULT = 50
_LIMIT_MAX = 200
_DETAIL_VERSION_LIMIT = 200

# AssetImportError.reason → HTTP 매핑. allowlist/스킴/자격증명 정책 위반은
# 클라이언트가 고칠 수 있는 요청 문제라 403/422로 구분한다 — fetch·추출
# 실패는 job 안에서 발생하므로 여기 오지 않는다.
_IMPORT_ERROR_STATUS = {
    "validation_failed": (422, "validation_failed"),
    "invalid_url": (422, "validation_failed"),
    "not_allowed_scheme": (422, "validation_failed"),
    "credentials_in_url": (422, "validation_failed"),
    "host_not_allowed": (403, "asset_source_not_allowed"),
}


def _import_err(request: Request, ctx: Any, exc: AssetImportError) -> JSONResponse:
    status, code = _IMPORT_ERROR_STATUS.get(exc.reason, (422, "validation_failed"))
    return ctx.err(status, code, str(exc), request)


def _json_field(row: dict[str, Any], key: str) -> Any:
    """JSON TEXT 컬럼을 응답용 파싱 — 깨진 값은 원문 대신 빈 컨테이너."""
    raw = row.get(key)
    if not raw:
        return {} if key == "manifest" else []
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return {} if key == "manifest" else []


def _source_json(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row.get("id"),
        "organization_id": row.get("organization_id") or "",
        "source_url": row.get("source_url") or "",
        "allowed": bool(row.get("allowed")),
        "source_type": row.get("source_type") or "",
        "policy_version": row.get("policy_version") or "",
    }


def _version_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "asset_id": row.get("asset_id"),
        "source_ref": row.get("source_ref") or "",
        "content_hash": row.get("content_hash") or "",
        "manifest": _json_field(row, "manifest"),
        "permissions": _json_field(row, "permissions"),
        "dependencies": _json_field(row, "dependencies"),
        "artifact_ref_id": row.get("artifact_ref_id") or "",
        "created_at": row.get("created_at"),
    }


def _asset_json(
    row: dict[str, Any],
    *,
    source: dict[str, Any] | None,
    latest_version: dict[str, Any] | None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    license_ = str(row.get("license") or "")
    return {
        "id": row.get("id"),
        "organization_id": row.get("organization_id") or "",
        "source_id": row.get("source_id") or "",
        "asset_type": row.get("asset_type") or "",
        "upstream_id": row.get("upstream_id") or "",
        "name": row.get("name") or "",
        "provider": row.get("provider") or "",
        "license": license_,
        # 미확인 라이선스는 명시 표시 — 빈 문자열을 미확인으로 해석한다
        # (추측 금지, constitution III / T020).
        "license_status": "declared" if license_ else "unverified",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "source": _source_json(source),
        "latest_version": (
            {
                "id": latest_version.get("id"),
                "source_ref": latest_version.get("source_ref") or "",
                "content_hash": latest_version.get("content_hash") or "",
                "artifact_ref_id": latest_version.get("artifact_ref_id") or "",
                "created_at": latest_version.get("created_at"),
            }
            if latest_version is not None
            else None
        ),
        # US2 — 한국어 설명(완료된 readme 분석)과 추천 근거 블록.
        # 분석이 없거나 미완료면 description_ko는 None, recommendation은
        # 관측 근거만 담는다(안전·설치 가능 단정 없음, support_status=unknown).
        "description_ko": (extras or {}).get("description_ko"),
        "recommendation": (extras or {}).get("recommendation"),
    }


def _parse_limit(request: Request, ctx: Any) -> tuple[int, JSONResponse | None]:
    """?limit= 파싱 — 기본 50, 최대 200 클램프. 비정수·1 미만은 422."""
    raw = request.query_params.get("limit", "")
    if not raw:
        return _LIMIT_DEFAULT, None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 0, ctx.err(422, "invalid_limit", "limit must be an integer", request)
    if n < 1:
        return 0, ctx.err(422, "invalid_limit", "limit must be >= 1", request)
    return min(n, _LIMIT_MAX), None


def _parse_cursor(request: Request, ctx: Any) -> tuple[tuple[str, str] | None, JSONResponse | None]:
    """?cursor= 디코드 — (created_at,id) 2파트. 형식 오류는 422."""
    raw = request.query_params.get("cursor", "")
    if not raw:
        return None, None
    decoded = cursor_decode(raw, parts=2)
    if decoded is None:
        return None, ctx.err(422, "invalid_cursor", "cursor is malformed", request)
    return (decoded[0], decoded[1]), None


def _source_map(store: Any, scope_org: str) -> dict[str, dict[str, Any]]:
    """페이지 내 source_id → source 행 — 조직+공개 출처 일괄 조회."""
    out: dict[str, dict[str, Any]] = {}
    for row in store.list_sources(scope_org, include_public=True, limit=1000):
        out[str(row.get("id") or "")] = row
    return out


def register(app: FastAPI, ctx: Any) -> None:
    @app.get("/api/v1/assets")
    def list_assets(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        limit, err = _parse_limit(request, ctx)
        if err is not None:
            return err
        cursor, err = _parse_cursor(request, ctx)
        if err is not None:
            return err
        query = (request.query_params.get("query") or "").strip()[:200]
        asset_type = (request.query_params.get("type") or "").strip()[:50]
        provider = (request.query_params.get("provider") or "").strip()[:200]
        # store는 n을 받아 n+1까지 읽어 자른다 — has_more 판정을 위해
        # limit+1을 요청한다(최대 200 클램프라 limit=200이면 +1 피크는
        # store 상한 1000 안에서 가능).
        rows = store.search_assets(
            scope.org_id,
            query=query,
            asset_type=asset_type,
            provider=provider,
            limit=limit + 1,
            cursor=cursor,
        )
        page = rows[:limit]
        nc = next_cursor(
            rows,
            limit,
            key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")),
        )
        versions = store.latest_asset_versions([str(r.get("id") or "") for r in page])
        sources = _source_map(store, scope.org_id)
        extras = asset_extras(store, scope.org_id, page, versions)
        items = [
            _asset_json(
                r,
                source=sources.get(str(r.get("source_id") or "")),
                latest_version=versions.get(str(r.get("id") or "")),
                extras=extras.get(str(r.get("id") or "")),
            )
            for r in page
        ]
        return {"items": items, "next_cursor": nc}

    @app.get("/api/v1/assets/{asset_id}")
    def get_asset(asset_id: str, request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        asset = store.get_asset(asset_id)
        asset_org = str((asset or {}).get("organization_id") or "")
        # 조직 자산 또는 공개 카탈로그만 — 다른 조직 자산은 404로 존재를 숨긴다.
        if asset is None or (asset_org not in ("", scope.org_id)):
            return ctx.err(404, "not_found", "asset not found", request)
        source = None
        source_id = str(asset.get("source_id") or "")
        if source_id:
            candidate = store.get_source(source_id)
            # 출처 메타데이터도 조직 범위 안에서만 노출 — 공개 카탈로그와
            # 자산 소유 조직의 출처만 허용한다.
            if candidate is not None and str(candidate.get("organization_id") or "") in (
                "",
                asset_org,
                scope.org_id,
            ):
                source = candidate
        versions = store.list_asset_versions(asset_id, limit=_DETAIL_VERSION_LIMIT)
        version_items: list[dict[str, Any]] = []
        # store는 created_at ASC — 응답은 최신 버전 우선(DESC)으로 내려
        # latest_version(versions[-1])과 versions[0]이 같은 행을 가리키게 한다.
        for v in reversed(versions):
            vj = _version_json(v)
            ref_id = str(v.get("artifact_ref_id") or "")
            artifact = None
            if ref_id:
                ref = store.get_artifact_ref(ref_id)
                # 다른 조직 artifact 메타데이터는 노출하지 않는다.
                ref_org = str((ref or {}).get("organization_id") or "")
                if ref is not None and ref_org in ("", asset_org, scope.org_id):
                    artifact = {
                        "id": ref.get("id"),
                        "sha256": ref.get("sha256"),
                        "size_bytes": ref.get("size_bytes"),
                        "media_type": ref.get("media_type") or "",
                    }
            vj["artifact"] = artifact
            # README 분석 참조 — 요청 조직의 최신 분석 1건을 연결한다.
            analyses = store.list_readme_analyses(
                scope.org_id,
                asset_version_id=str(v.get("id") or ""),
                limit=1,
            )
            latest = analyses[0] if analyses else None
            vj["readme_analysis"] = (
                {
                    "id": latest.get("id"),
                    "status": latest.get("status"),
                    "language": latest.get("language") or "",
                    "source_hash": latest.get("source_hash") or "",
                    "created_at": latest.get("created_at"),
                }
                if latest is not None
                else None
            )
            version_items.append(vj)
        latest_version = versions[-1] if versions else None
        extras = asset_extras(
            store,
            scope.org_id,
            [asset],
            {str(asset.get("id") or ""): latest_version} if latest_version is not None else {},
        )
        body = _asset_json(
            asset,
            source=source if isinstance(source, dict) else None,
            latest_version=latest_version,
            extras=extras.get(str(asset.get("id") or "")),
        )
        body["versions"] = version_items
        # 호환성 판정(capability 조합 평가는 M3 범위) — 미확인을 명시한다.
        body["compatibility"] = {"status": "unknown"}
        return body

    @app.post("/api/v1/asset-imports")
    async def create_asset_import(request: Request) -> Any:
        store = request.app.state.store
        settings = getattr(request.app.state, "settings", None)
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = IdempotencyGuard.begin(
            request,
            store,
            principal_id=principal_id(scope),
            route=f"{request.method} {request.url.path}",
            body=body,
        )
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        if not isinstance(payload, dict):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        try:
            result = enqueue_import(
                store,
                settings,
                organization_id=scope.org_id,
                source_url=str(payload.get("source_url") or ""),
                ref=str(payload.get("ref") or ""),
                requested_by=principal_id(scope),
            )
        except AssetImportError as e:
            guard.release()
            return _import_err(request, ctx, e)
        job = result["job"]
        resp = {
            "job_id": str(job.get("id") or ""),
            # resource_id는 enqueue 시점엔 요청 기술자 — job 완료 시
            # GET /jobs/{id}의 resource_id가 asset_version_id로 확정된다.
            "resource_id": str(job.get("resource_id") or ""),
            "resource_type": "asset_version",
            "status": "queued",
            "status_url": f"/api/v1/jobs/{job.get('id')}",
        }
        ctx._audit(
            request,
            "asset_import_enqueued",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={
                "job_id": resp["job_id"],
                "deduplicated": bool(result.get("deduplicated")),
            },
        )
        guard.store_response(status=202, payload=resp, resource_id=resp["job_id"])
        return JSONResponse(status_code=202, content=resp)

    # ---- 허용 출처(sources) 관리 — 계약 §3에 경로 미명시, T019 진입점 ----

    @app.get("/api/v1/asset-sources")
    def list_asset_sources(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="viewer")
        if denied is not None:
            return denied
        assert scope is not None
        rows = store.list_sources(scope.org_id, include_public=True, limit=500)
        return {"items": [_source_json(r) for r in rows]}

    @app.post("/api/v1/asset-sources")
    async def create_asset_source(request: Request) -> Any:
        store = request.app.state.store
        scope, denied = require_org(request, ctx, store, min_role="operator")
        if denied is not None:
            return denied
        assert scope is not None
        body = await request.body()
        guard = IdempotencyGuard.begin(
            request,
            store,
            principal_id=principal_id(scope),
            route=f"{request.method} {request.url.path}",
            body=body,
        )
        if isinstance(guard, JSONResponse):
            return guard
        if guard.replay_response is not None:
            return guard.replay_response
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        if not isinstance(payload, dict):
            guard.release()
            return ctx.err(422, "validation_failed", "request body must be a JSON object", request)
        source_url = str(payload.get("source_url") or "").strip()
        if not source_url or len(source_url) > 2048:
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "source_url is required (<= 2048 chars)",
                request,
                details={"field": "source_url"},
            )
        try:
            from urllib.parse import urlsplit

            parts = urlsplit(source_url)
            if parts.scheme not in ("https", "http") or not parts.hostname:
                raise ValueError("bad url")
        except ValueError:
            guard.release()
            return ctx.err(
                422,
                "validation_failed",
                "source_url must be a valid http(s) URL",
                request,
                details={"field": "source_url"},
            )
        existing = store.find_source_by_url(scope.org_id, source_url)
        if existing is not None and str(existing.get("organization_id") or "") == scope.org_id:
            guard.release()
            return ctx.err(
                409,
                "source_exists",
                "a source with this URL already exists for the organization",
                request,
            )
        row = store.create_source(
            organization_id=scope.org_id,
            source_url=source_url,
            allowed=bool(payload.get("allowed", True)),
            source_type=str(payload.get("source_type") or "")[:50],
            policy_version=str(payload.get("policy_version") or "")[:50],
        )
        resp = _source_json(row) or {}
        ctx._audit(
            request,
            "asset_source_created",
            organization_id=scope.org_id,
            actor_type=scope.kind,
            actor_id=principal_id(scope),
            details={"source_id": row.get("id"), "allowed": bool(row.get("allowed"))},
        )
        guard.store_response(status=201, payload=resp, resource_id=str(row.get("id") or ""))
        return JSONResponse(status_code=201, content=resp)
