"""자산 카탈로그 서비스 — import 오케스트레이션·검색 (04 §4, spec US1).

계약 (06_API §3, 07_DB §4):
- enqueue_import: POST /asset-imports의 사전 검증 + job 생성.
  source_url은 허용 출처(sources.allowed=1, org+공개)·HTTPS·자격증명
  없음만 접수 — SSRF/DNS/리다이렉트/압축 검사는 fetcher/extractor가
  job 실행 시점에 수행한다(정책이 enqueue 이후 바뀔 수 있으므로
  run_import가 allowlist를 다시 계산한다).
- run_import: fetch → extract → artifact 저장 → Asset/AssetVersion.
  ref는 불변 핀으로 source_ref에 그대로 고정한다 — 임의 VCS ref 해석은
  이 generic fetch 경로에서 불가하므로 manifest가 제공하는 commit/
  version은 manifest 메타데이터에만 기록한다(해석 불가를 성공으로
  위장하지 않는다 — spec Edge Cases).
- AssetVersion은 불변 — (asset_id,source_ref,content_hash) 기존 행이
  있으면 재사용하고, 내용이 바뀌면 새 버전을 INSERT한다. 기존 행을
  UPDATE하지 않는다(07 §4, FR-002).

job 계약: jobs.kind=JOB_KIND("asset_import"), resource_id는 enqueue 시
요청 기술자 JSON({"source_url","ref","requested_by","source_id"})이고
완료 시 set_job_resource_id로 asset_version_id로 교체된다 — jobs
스키마에 payload 컬럼이 없어 resource_id가 유일한 작업별 채널이다
(계약 모호성 — 리포트 참조). jobs.organization_id가 조직 컨텍스트.

비신뢰 경계: fetch·추출 결과는 데이터일 뿐 실행하지 않는다.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..artifacts.base import create_ref
from ..artifacts.local import LocalArtifactStore
from ..store.db import Store
from ..store.util import _iso, _now
from ..workers.jobs import register_handler
from . import extractor
from .extractor import ExtractedFile, ExtractionError
from .fetcher import FetchError, collect_allowlist_hosts, fetch_url

logger = logging.getLogger("agentcenter.services.catalog")

JOB_KIND = "asset_import"

_SOURCE_URL_MAX = 2048
_REF_MAX = 500
_NAME_MAX = 200
_MANIFEST_NAMES = ("manifest.json", "package.json")
_README_LICENSE_MAX_BYTES = 256 * 1024
# manifest.readme.text 상한(문자) — readme_analysis.resolve_readme_input의
# manifest.readme={"text","path"} 계약과 정렬한다. 바이트 상한은 UTF-8
# 최대 4B/문자 + 여유를 둔 보수적 값.
_README_TEXT_MAX_CHARS = 1_000_000
_README_MAX_BYTES = _README_TEXT_MAX_CHARS * 4
_LICENSE_LINE_RE = re.compile(
    r"^\s*(?:license|licence|라이선스)\s*[:=]\s*[`'\"]?([A-Za-z0-9._+\- ]{2,64})",
    re.IGNORECASE | re.MULTILINE,
)


class AssetImportError(Exception):
    """import 실패 — reason이 호출부의 오류 분류·로그 코드다.

    reason: validation_failed | invalid_url | not_allowed_scheme |
    credentials_in_url | host_not_allowed | invalid_payload |
    fetch_failed | too_large | too_many_redirects | private_address |
    extraction_* (extractor.reason 그대로) | artifact_store | not_found"""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        super().__init__(message or reason)


# ---------- 출처 정책 ----------


def _extra_allowed_hosts(settings: Any) -> list[str]:
    raw = str(getattr(settings, "asset_allowed_hosts", "") or "")
    return [h.strip() for h in raw.split(",") if h.strip()]


def allowed_hosts(store: Store, settings: Any, organization_id: str) -> set[str]:
    """이 조직이 import할 수 있는 호스트 집합 — sources.allowed=1
    (org+공개) + AGENTCENTER_ASSET_ALLOWED_HOSTS 추가분.

    collect_allowlist_hosts(fetcher)는 list_sources 기본 limit=200에
    묶여 있다 — 승인 출처가 200건을 넘으면 뒤쪽 호스트가 누락되므로
    같은 규칙으로 상위 limit을 재조회해 합친다(fetcher.py는 수정 범위
    밖이라 여기서 보완)."""
    hosts = collect_allowlist_hosts(
        store, organization_id, extra_hosts=_extra_allowed_hosts(settings)
    )
    try:
        rows = store.list_sources(
            organization_id, include_public=True, allowed_only=True, limit=1000
        )
    except Exception:
        logger.warning("sources re-list failed — keeping base allowlist", exc_info=True)
        rows = []
    for row in rows:
        try:
            host = (urlsplit(str(row.get("source_url") or "")).hostname or "").lower()
        except ValueError:
            continue
        if host:
            hosts.add(host.rstrip("."))
    return hosts


def _host_in_allowlist(host: str, hosts: set[str]) -> bool:
    """fetcher._host_allowed와 동일 규칙 — 정확 일치 또는 점 경계 접미사."""
    host = host.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in hosts)


def _check_source_url(store: Store, settings: Any, organization_id: str, source_url: str) -> str:
    """enqueue 시점 경량 정책 검사 — (host) 반환, 위반 시 AssetImportError.

    DNS 재해석·사설 IP·리다이렉트 재검사는 fetcher가 job 실행 시 수행한다
    — 여기서는 스킴·자격증명·allowlist 호스트만 본다(fail-fast 4xx용)."""
    url = source_url.strip()
    try:
        parts = urlsplit(url)
    except ValueError as e:
        raise AssetImportError("invalid_url", f"invalid source_url: {e}") from e
    scheme = parts.scheme.lower()
    if scheme != "https":
        # http는 allow_private_networks(테스트 전용)에서만 fetcher가 허용 —
        # import API는 운영 경로이므로 https만 받는다.
        raise AssetImportError("not_allowed_scheme", "source_url must use https")
    if parts.username is not None or parts.password is not None:
        raise AssetImportError("credentials_in_url", "userinfo credentials are not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise AssetImportError("invalid_url", "source_url has no host")
    hosts = allowed_hosts(store, settings, organization_id)
    if not _host_in_allowlist(host, hosts):
        raise AssetImportError("host_not_allowed", f"host is not an allowed asset source: {host}")
    return host


def _matching_source(store: Store, organization_id: str, host: str) -> dict[str, Any] | None:
    """요청 호스트를 커버하는 allowed source 행 — source_id·policy_version
    기록용. 복수 매칭 시 가장 긴(구체적인) 호스트의 출처를 고른다."""
    best: dict[str, Any] | None = None
    best_len = -1
    for row in store.list_sources(
        organization_id, include_public=True, allowed_only=True, limit=1000
    ):
        try:
            src_host = (urlsplit(str(row.get("source_url") or "")).hostname or "").lower()
        except ValueError:
            continue
        src_host = src_host.rstrip(".")
        if not src_host:
            continue
        matched = host == src_host or host.endswith("." + src_host)
        if matched and len(src_host) > best_len:
            best = dict(row)
            best_len = len(src_host)
    return best


# ---------- enqueue ----------


def _encode_request(
    *,
    source_url: str,
    ref: str,
    requested_by: str,
    source_id: str,
) -> str:
    return json.dumps(
        {
            "source_url": source_url,
            "ref": ref,
            "requested_by": requested_by,
            "source_id": source_id,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_request(resource_id: str) -> dict[str, Any]:
    try:
        payload = json.loads(resource_id)
    except (TypeError, ValueError) as e:
        raise AssetImportError("invalid_payload", "job resource_id is not a request") from e
    if not isinstance(payload, dict):
        raise AssetImportError("invalid_payload", "job resource_id is not an object")
    return payload


def _find_pending_import(
    store: Store, organization_id: str, source_url: str, ref: str
) -> dict[str, Any] | None:
    """동일 (org, source_url, ref)의 queued/running import job — 중복 enqueue
    방지. 목록 스캔은 조직 job 수가 파일럿 규모에서 충분히 작다."""
    for state in ("queued", "running"):
        # list_jobs 상한(1000)까지 명시 — 기본 50에 묶여 중복 검사를
        # 놓치지 않게 한다(파일럿 규모에서 전수 스캔 가능).
        for job in store.list_jobs(organization_id, state=state, limit=1000):
            if str(job.get("kind") or "") != JOB_KIND:
                continue
            try:
                payload = _decode_request(str(job.get("resource_id") or ""))
            except AssetImportError:
                continue
            if (
                str(payload.get("source_url") or "") == source_url
                and str(payload.get("ref") or "") == ref
            ):
                return job
    return None


def enqueue_import(
    store: Store,
    settings: Any,
    *,
    organization_id: str,
    source_url: str,
    ref: str,
    requested_by: str = "",
) -> dict[str, Any]:
    """import job 접수 — 정책 사전검사 + queued job 생성.

    반환 {"job", "source", "deduplicated"}. 동일 요청이 이미 진행 중이면
    새 job 없이 기존 job을 반환한다(deduplicated=True) — Idempotency-Key
    재시도와 별개의 도메인 수준 중복 방지."""
    url = str(source_url or "").strip()
    pinned = str(ref or "").strip()
    if not url or len(url) > _SOURCE_URL_MAX:
        raise AssetImportError(
            "validation_failed", f"source_url is required (<= {_SOURCE_URL_MAX} chars)"
        )
    if not pinned or len(pinned) > _REF_MAX:
        raise AssetImportError("validation_failed", f"ref is required (<= {_REF_MAX} chars)")
    if not organization_id:
        raise AssetImportError("validation_failed", "organization context required")
    host = _check_source_url(store, settings, organization_id, url)
    source = _matching_source(store, organization_id, host)

    existing = _find_pending_import(store, organization_id, url, pinned)
    if existing is not None:
        logger.info(
            "asset import deduplicated org=%s job=%s url_host=%s",
            organization_id,
            existing.get("id"),
            host,
        )
        return {"job": existing, "source": source, "deduplicated": True}

    resource_id = _encode_request(
        source_url=url,
        ref=pinned,
        requested_by=requested_by,
        source_id=str((source or {}).get("id") or ""),
    )
    # DEFER: 조직별 동시 import job 수 제한(레이트 리밋)은 스펙 결정이
    # 필요해 보류 — 현 상태는 _find_pending_import의 (url,ref) 중복
    # 방지만 있다(리뷰 지적).
    job = store.create_job(
        JOB_KIND,
        organization_id=organization_id,
        resource_id=resource_id,
    )
    logger.info(
        "asset import enqueued org=%s job=%s url_host=%s ref=%s",
        organization_id,
        job.get("id"),
        host,
        pinned[:_REF_MAX],
    )
    return {"job": job, "source": source, "deduplicated": False}


# ---------- 실행 ----------


def artifact_store_for(settings: Any) -> LocalArtifactStore:
    """import가 쓰는 artifact blob 저장소 — artifacts 라우터와 동일 규칙."""
    root = getattr(settings, "artifact_root", None) or Path("data/artifacts")
    return LocalArtifactStore(root)


def _filename_from_url(url: str) -> str:
    try:
        name = urlsplit(url).path.rsplit("/", 1)[-1]
    except ValueError:
        return ""
    # 쿼리/프래그먼트·경로 트래버설 문자는 파일명으로 쓰지 않는다.
    name = name.split("?")[0].split("#")[0]
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return ""
    return name[:255]


def _safe_json_loads(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _find_manifest(files: list[ExtractedFile]) -> tuple[str, dict[str, Any]]:
    """manifest.json/package.json 탐색 — 루트 우선, 그다음 단일 디렉터리
    깊이까지. 반환 (경로, 파싱 dict). 없으면 ("", {})."""
    by_path = {f.path: f for f in files}
    for name in _MANIFEST_NAMES:
        f = by_path.get(name)
        if f is not None:
            return name, _safe_json_loads(f.content.decode("utf-8", errors="replace"))
    # <dir>/manifest.json 형태 — 아카이브가 단일 루트 디렉터리인 경우.
    for f in files:
        parts = f.path.split("/")
        if len(parts) == 2 and parts[1] in _MANIFEST_NAMES:
            return f.path, _safe_json_loads(f.content.decode("utf-8", errors="replace"))
    return "", {}


def _license_from_files(files: list[ExtractedFile], manifest: dict[str, Any]) -> str:
    """라이선스 필드 추출 — manifest 우선, 없으면 README의 license 표기.

    미확인은 ""로 반환한다 — 호출부·API가 unverified로 명시 표시한다
    (추측 금지, constitution III, T020)."""
    for key in ("license", "licence"):
        value = manifest.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
        if isinstance(value, dict):  # package.json {"license": {"type": ...}}
            inner = value.get("type")
            if isinstance(inner, str) and inner.strip():
                return inner.strip()[:200]
    for f in files:
        base = f.path.rsplit("/", 1)[-1].upper()
        if base.startswith("README") and len(f.content) <= _README_LICENSE_MAX_BYTES:
            text = f.content.decode("utf-8", errors="replace")
            m = _LICENSE_LINE_RE.search(text)
            if m:
                return m.group(1).strip()[:200]
    return ""


def _readme_pointer(files: list[ExtractedFile]) -> dict[str, Any] | None:
    """아카이브 내 README 포인터 — manifest.readme 계약용.

    _license_from_files와 같은 README* 이름 규칙을 쓰되, 디코딩 가능한
    UTF-8이고 1,000,000자 이내면 {"text","path"}를, 크기 초과·바이너리면
    {"path","note"}만 저장한다(본문을 넣지 않는다 — resolve_readme_input은
    text가 없으면 no_readme로 명시 실패한다). 후보가 없으면 None."""
    candidates = sorted(
        (f for f in files if f.path.rsplit("/", 1)[-1].upper().startswith("README")),
        key=lambda f: (len(f.path), f.path),
    )
    if not candidates:
        return None
    f = candidates[0]
    if len(f.content) <= _README_MAX_BYTES:
        try:
            text = f.content.decode("utf-8")
        except UnicodeDecodeError:
            text = ""
        if text and len(text) <= _README_TEXT_MAX_CHARS:
            return {"text": text, "path": f.path}
    return {"path": f.path, "note": "readme_too_large_or_binary"}


def _detect_asset_type(files: list[ExtractedFile], manifest: dict[str, Any]) -> str:
    """자산 유형 추정 — manifest 명시값 우선, 파일 구성으로 보조 판정."""
    explicit = str(manifest.get("type") or manifest.get("asset_type") or "").strip()
    if explicit:
        return explicit[:50]
    names = {f.path.rsplit("/", 1)[-1].upper() for f in files}
    paths = {f.path.lower() for f in files}
    if "SKILL.MD" in names:
        return "skill"
    if "PLUGIN.JSON" in names or "PLUGIN.MD" in names:
        return "plugin"
    if any(p.endswith(("mcp.json", ".mcp.json")) for p in paths):
        return "mcp"
    return "package"


def _detect_name_provider(
    files: list[ExtractedFile],
    manifest: dict[str, Any],
    source_url: str,
    host: str,
) -> tuple[str, str, str]:
    """(name, provider, upstream_id) — manifest 값 우선, 없으면 URL/host."""
    name = ""
    for key in ("name", "title", "display_name"):
        value = manifest.get(key)
        if isinstance(value, str) and value.strip():
            name = value.strip()
            break
    if not name:
        name = _filename_from_url(source_url) or host or "asset"
    name = name[:_NAME_MAX]

    provider = ""
    for key in ("provider", "author", "vendor", "publisher"):
        value = manifest.get(key)
        if isinstance(value, str) and value.strip():
            provider = value.strip()[:200]
            break
    if not provider:
        provider = host[:200]

    upstream = ""
    for key in ("repository", "homepage", "url", "source"):
        value = manifest.get(key)
        if isinstance(value, str) and value.strip():
            upstream = value.strip()[:500]
            break
    return name, provider, upstream


def _manifest_summary(
    manifest: dict[str, Any], *, manifest_path: str, license_: str
) -> dict[str, Any]:
    """asset_versions.manifest 컬럼 — 원본 manifest 전체는 크기 제한이
    없으므로 요약 필드만 저장한다(비밀·대용량 본문 유입 방지)."""
    summary: dict[str, Any] = {"license": license_ or "unverified"}
    if manifest_path:
        summary["manifest_path"] = manifest_path
    for key in ("name", "version", "description", "type", "author"):
        value = manifest.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            summary[key] = str(value)[:500]
    return summary


def _extract_dependencies_permissions(
    manifest: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """dependencies·permissions를 목록으로 정규화 — dict는 키 목록."""
    deps: list[str] = []
    raw_deps = manifest.get("dependencies")
    if isinstance(raw_deps, dict):
        deps = sorted(str(k) for k in raw_deps.keys())
    elif isinstance(raw_deps, list):
        deps = sorted(str(d) for d in raw_deps)
    perms: list[str] = []
    raw_perms = manifest.get("permissions")
    if isinstance(raw_perms, dict):
        perms = sorted(str(k) for k in raw_perms.keys())
    elif isinstance(raw_perms, list):
        perms = sorted(str(p) for p in raw_perms)
    return deps[:500], perms[:200]


def _store_artifact(
    store: Store,
    artifact_store: LocalArtifactStore,
    organization_id: str,
    data: bytes,
    *,
    media_type: str,
) -> dict[str, Any]:
    """원본 bytes를 artifact 저장소에 고정하고 artifact_refs 행을 연결.

    content-addressed storage_key이므로 동일 내용 재import는 기존 ref를
    재사용한다(UNIQUE(storage_key) 충돌 회피)."""
    try:
        put = artifact_store.put(organization_id, data, media_type=media_type)
    except Exception as e:
        raise AssetImportError("artifact_store", f"artifact put failed: {e}") from e
    storage_key = str(put.get("storage_key") or "")
    existing = store.get_artifact_ref_by_key(storage_key)
    if existing is not None:
        if existing.get("deleted_at"):
            # tombstone된 ref를 재사용하면 스캔이 artifact_missing으로 실패
            # 한다 — 삭제 의도를 되살리지 않고 명시적으로 거부한다.
            raise AssetImportError(
                "artifact_deleted",
                "artifact ref was deleted; re-import under a different source",
            )
        return existing
    try:
        return create_ref(
            store,
            organization_id,
            put,
            media_type=media_type,
        )
    except store._integrity_errors:
        # 동시 import가 같은 storage_key ref를 먼저 만들었다 — 기존 행 재사용.
        got = store.get_artifact_ref_by_key(storage_key)
        if got is not None and not got.get("deleted_at"):
            return got
        # ref가 없거나 tombstone 상태면 IntegrityError를 그대로 올리지 않고
        # 도메인 오류로 변환 — dispatcher 재시도 에러코드를 일관되게 한다.
        raise AssetImportError(
            "artifact_deleted",
            "artifact ref was deleted; re-import under a different source",
        ) from None


def run_import(
    store: Store,
    settings: Any,
    *,
    organization_id: str,
    source_url: str,
    ref: str,
    artifact_store: LocalArtifactStore | None = None,
    fetch_fn: Any = None,
) -> dict[str, Any]:
    """import 1건 실행 — fetch→extract→artifact→Asset/AssetVersion.

    반환 {"asset_id","asset_version_id","content_hash","reused","asset"}.
    실패는 AssetImportError로 올린다 — job 재시도/failed 전이는
    dispatcher의 fencing 계약이 처리한다."""
    if not organization_id:
        raise AssetImportError("validation_failed", "organization context required")
    url = source_url.strip()
    pinned = ref.strip()
    if not url or not pinned:
        raise AssetImportError("validation_failed", "source_url and ref are required")

    fetch = fetch_fn or fetch_url
    hosts = allowed_hosts(store, settings, organization_id)
    max_bytes = int(getattr(settings, "asset_fetch_max_bytes", 50 * 1024 * 1024))
    timeout = float(getattr(settings, "asset_fetch_timeout_seconds", 30.0))
    try:
        result = fetch(
            url,
            allowlist_hosts=hosts,
            max_bytes=max_bytes,
            timeout=timeout,
        )
    except FetchError as e:
        raise AssetImportError(e.reason, str(e)) from e
    except Exception as e:
        raise AssetImportError("fetch_failed", f"fetch error: {type(e).__name__}") from e

    data: bytes = result.data
    final_url = str(getattr(result, "final_url", "") or url)
    content_type = str(getattr(result, "content_type", "") or "")
    filename = _filename_from_url(final_url) or _filename_from_url(url)

    try:
        files = extractor.extract_archive(data, filename or "asset")
    except ExtractionError as e:
        if e.reason == "unsupported_format":
            # 압축이 아닌 단일 파일 자산 — 원본 bytes를 그대로 1개 파일로.
            files = [ExtractedFile(path=filename or "asset", content=data)]
        else:
            raise AssetImportError(f"extraction_{e.reason}", str(e)) from e
    if not files:
        raise AssetImportError("extraction_empty", "archive contains no files")

    manifest_path, manifest = _find_manifest(files)
    license_ = _license_from_files(files, manifest)
    deps, perms = _extract_dependencies_permissions(manifest)
    asset_type = _detect_asset_type(files, manifest)
    name, provider, upstream = _detect_name_provider(
        files, manifest, url, _hostname(final_url) or _hostname(url) or ""
    )

    ast = artifact_store or artifact_store_for(settings)
    media_type = content_type or "application/octet-stream"
    ref_row = _store_artifact(store, ast, organization_id, data, media_type=media_type)
    # content_hash는 artifact_refs.sha256(원본 아카이브 bytes의 sha256)과
    # 같은 도메인이어야 한다 — scanner._load_scan_inputs가 두 값을 직접
    # 비교해 hash_mismatch를 판정하므로, 추출 파일 복합 해시를 쓰면 모든
    # 실서버 import가 partial 스캔으로 이어진다.
    content_hash = str(ref_row.get("sha256") or "")
    if not content_hash:
        raise AssetImportError("artifact_store", "artifact ref has no sha256")

    # 출처 행 — 요청 호스트가 허용 출처와 매칭되면 source_id를 기록한다.
    host = _hostname(final_url) or _hostname(url) or ""
    source = _matching_source(store, organization_id, host.lower().rstrip("."))
    source_id = str((source or {}).get("id") or "")

    # source_id가 비어 있는(허용 출처 행과 매칭 안 된) import는 provider까지
    # 묶어 dedup한다 — provider는 manifest 명시값이 없으면 다운로드 호스트로
    # 채워지므로 host가 dedup 키에 들어간다. provider 명시 자산은 같은
    # provider+name이면 동일 업스트림으로 보고 합치는 기존 의미를 유지한다.
    asset = store.find_asset(
        organization_id,
        source_id=source_id,
        name=name,
        provider=provider if not source_id else "",
    )
    if asset is None:
        asset = store.create_asset(
            organization_id=organization_id,
            source_id=source_id,
            asset_type=asset_type,
            upstream_id=upstream,
            name=name,
            provider=provider,
            license=license_,
        )
        logger.info(
            "asset created org=%s asset=%s name=%s type=%s",
            organization_id,
            asset.get("id"),
            name,
            asset_type,
        )
    else:
        # license가 처음 확인됐으면 자산 행에 반영 — assets는 mutable
        # 메타데이터 행이다(버전 불변 규칙은 asset_versions에 적용).
        if license_ and not str(asset.get("license") or ""):
            with store.tx() as c:
                c.execute(
                    "UPDATE assets SET license=?, updated_at=? WHERE id=?",
                    (license_, _iso(_now()), str(asset["id"])),
                )
            asset = store.get_asset(str(asset["id"])) or asset

    version = store.get_asset_version_by_key(
        str(asset["id"]), source_ref=pinned, content_hash=content_hash
    )
    reused = version is not None
    if version is None:
        # 아카이브 import도 README 분석 대상이 되도록 manifest.readme에
        # 포인터를 심는다 — resolve_readme_input이 이 필드를 최우선으로 읽는다.
        manifest_summary = _manifest_summary(
            manifest, manifest_path=manifest_path, license_=license_
        )
        readme = _readme_pointer(files)
        if readme is not None:
            manifest_summary["readme"] = readme
        try:
            version = store.create_asset_version(
                asset_id=str(asset["id"]),
                source_ref=pinned,
                content_hash=content_hash,
                manifest=manifest_summary,
                permissions=perms,
                dependencies=deps,
                artifact_ref_id=str(ref_row.get("id") or ""),
            )
        except store._integrity_errors:
            # 동시 import 경합 — UNIQUE(asset_id,source_ref,content_hash)가
            # 이겼으므로 기존 버전을 재사용한다(불변 버전 규칙 유지).
            version = store.get_asset_version_by_key(
                str(asset["id"]), source_ref=pinned, content_hash=content_hash
            )
            if version is None:
                raise
            reused = True
        logger.info(
            "asset version %s org=%s asset=%s version=%s hash=%s",
            "reused" if reused else "created",
            organization_id,
            asset.get("id"),
            (version or {}).get("id"),
            content_hash[:12],
        )

    return {
        "asset_id": str(asset["id"]),
        "asset": asset,
        "asset_version_id": str((version or {}).get("id") or ""),
        "content_hash": content_hash,
        "reused": reused,
        "source_ref": pinned,
    }


def _hostname(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


# ---------- 검색·추천 보조 (US2, 04 §4 AC-SM-02) ----------
#
# description_ko는 readme_analyses(US3)의 완료 분석 summary.text에서만
# 가져온다 — 분석이 없거나 미완료면 None(빈 문자열·추측으로 채우지 않는다).
# recommendation은 "설치 승인"이 아니라 근거 표시다: reasons는 관측된
# 사실의 코드 목록이고, 인기·별 수 같은 신호는 존재하지 않으므로
# 안전·설치 가능 여부를 어떤 필드로도 단정하지 않는다. 지원 상태는
# capability 평가(M3)가 아직 입력(작업 목적·클라이언트·OS)을 받지
# 않으므로 "unknown"을 명시한다(04 §4 "미확인을 명시").

_ANALYSIS_SCAN_LIMIT = 5
_ALT_VERSION_LIMIT = 5


def _completed_analysis_summary(
    store: Store, organization_id: str, asset_version_id: str
) -> str | None:
    """버전의 완료 readme 분석 summary.text — 한국어 설명 원천.

    최신 completed 분석의 summary.text — queued/failed/partial 행을
    SQL 단계에서 제외한다(최신 5건 스캔 후 Python 필터는 completed가
    그 뒤에 있으면 놓친다)."""
    if not asset_version_id:
        return None
    for row in store.list_readme_analyses(
        organization_id,
        asset_version_id=asset_version_id,
        status="completed",
        limit=_ANALYSIS_SCAN_LIMIT,
    ):
        summary = _safe_json_loads(str(row.get("summary") or ""))
        text = str(summary.get("text") or "").strip()
        if text:
            return text[:2000]
    return None


def _latest_scan_brief(
    store: Store, organization_id: str, asset_version_id: str
) -> dict[str, Any] | None:
    """버전의 최신 scan_reports 1건 — 상태·위험·완전성만 발췌."""
    if not asset_version_id:
        return None
    rows = store.list_scan_reports(organization_id, asset_version_id=asset_version_id, limit=1)
    if not rows:
        return None
    row = rows[0]
    return {
        "id": row.get("id"),
        "status": row.get("status") or "",
        "risk": row.get("risk") or "unknown",
        "completeness": row.get("completeness") or "unknown",
        "rule_version": row.get("rule_version") or "",
    }


def _alternative_versions(
    store: Store, asset_id: str, latest_version_id: str
) -> list[dict[str, Any]]:
    """같은 자산의 다른 버전 — '기존 대안'(고정 ref 후보) 필드.

    최신 버전 자신은 제외하고 최대 _ALT_VERSION_LIMIT개, 최신순."""
    rows = store.list_asset_versions(asset_id, limit=50)
    others = [v for v in rows if str(v.get("id") or "") != latest_version_id]
    out: list[dict[str, Any]] = []
    for v in reversed(others[-_ALT_VERSION_LIMIT:]):
        out.append(
            {
                "id": v.get("id"),
                "source_ref": v.get("source_ref") or "",
                "content_hash": v.get("content_hash") or "",
                "created_at": v.get("created_at"),
            }
        )
    return out


def build_recommendation(
    store: Store,
    organization_id: str,
    asset: dict[str, Any],
    latest_version: dict[str, Any] | None,
    *,
    installed_version_ids: set[str] | None = None,
) -> dict[str, Any]:
    """자산 1건의 추천 블록 — GET /assets 항목의 recommendation 값.

    reasons는 관측 근거의 코드 목록이다(라이선스 확인 여부, 설치 이력,
    분석·검사 이력). 안전·설치 가능 판정은 포함하지 않는다 — 스캔
    unknown/partial은 "검사 미완료"로만 표시하고 low/medium 등급을
    안전 보증으로 바꾸지 않는다(04 §4, spec US2-5)."""
    version_id = str((latest_version or {}).get("id") or "")
    license_ = str(asset.get("license") or "")
    reasons: list[str] = []
    if license_:
        reasons.append("license_declared")
    else:
        reasons.append("license_unverified")

    installed = bool(version_id) and version_id in (installed_version_ids or set())
    if installed:
        reasons.append("already_installed")

    description_ko = _completed_analysis_summary(store, organization_id, version_id)
    if description_ko is not None:
        reasons.append("analysis_available")

    scan = _latest_scan_brief(store, organization_id, version_id)
    if scan is not None:
        if scan["status"] == "completed" and scan["completeness"] == "complete":
            reasons.append("scan_completed")
        else:
            # failed/timed_out/partial/unknown — 완료로 위장하지 않는다.
            reasons.append("scan_incomplete")

    permissions = _json_list_field(latest_version, "permissions")
    alternatives = (
        _alternative_versions(store, str(asset.get("id") or ""), version_id)
        if latest_version is not None
        else []
    )
    return {
        "reasons": reasons,
        "required_permissions": permissions,
        "alternatives": alternatives,
        "installed": installed,
        "scan": scan,
        # capability 평가는 작업 목적·클라이언트·OS 입력이 필요 —
        # GET /assets는 그 입력을 받지 않으므로 항상 unknown을 명시한다.
        "support_status": {"status": "unknown"},
    }


def _json_list_field(row: dict[str, Any] | None, key: str) -> list[Any]:
    if not row:
        return []
    value = _json_field_value(row.get(key))
    return value if isinstance(value, list) else []


def _json_field_value(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return []
    return raw if raw is not None else []


def asset_extras(
    store: Store,
    organization_id: str,
    assets: list[dict[str, Any]],
    latest_versions: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """GET /assets 페이지 일괄 보강 — asset_id → {"description_ko",
    "recommendation"}.

    installed_version_ids는 페이지의 최신 버전 id 전체로 1회 조회한다
    (버전이 없는 자산은 ""로 빠진다)."""
    version_ids = [str(v.get("id") or "") for v in latest_versions.values() if v.get("id")]
    installed_ids = store.installed_asset_version_ids(organization_id, version_ids)
    extras: dict[str, dict[str, Any]] = {}
    for asset in assets:
        aid = str(asset.get("id") or "")
        version = latest_versions.get(aid)
        version_id = str((version or {}).get("id") or "")
        extras[aid] = {
            "description_ko": _completed_analysis_summary(store, organization_id, version_id),
            "recommendation": build_recommendation(
                store,
                organization_id,
                asset,
                version,
                installed_version_ids=installed_ids,
            ),
        }
    return extras


def handle_job(store: Store, settings: Any, job: dict[str, Any]) -> None:
    """asset_import job 핸들러 — (store, settings, claimed job) -> None.

    실패 시 예외를 던진다 — 재시도/failed 전이·fencing은 dispatcher 계약.
    완료 시 job.resource_id를 요청 기술자에서 asset_version_id로 교체해
    GET /jobs/{id}의 resource_id가 도메인 결과 ID가 되게 한다.
    asset_import는 별도 도메인 상태 행이 없다 — 최종 실패 시 고아가
    되는 running/queued 행도 없고 job 자체가 유일한 기록이다(C6 해당
    없음)."""
    try:
        payload = _decode_request(str(job.get("resource_id") or ""))
    except AssetImportError:
        # resource_id가 요청 기술자가 아니면 이미 완료돼 asset_version_id로
        # 교체된 job이다(핸들러 완료~finish_job 사이 크래시 재시도) —
        # 멱등 no-op으로 종료해 poison retry를 막는다.
        resource_id = str(job.get("resource_id") or "")
        if resource_id and store.get_asset_version(resource_id) is not None:
            logger.info(
                "asset import job already resolved job=%s version=%s",
                job.get("id"),
                resource_id,
            )
            return
        raise
    organization_id = str(job.get("organization_id") or "")
    result = run_import(
        store,
        settings,
        organization_id=organization_id,
        source_url=str(payload.get("source_url") or ""),
        ref=str(payload.get("ref") or ""),
    )
    job_id = str(job.get("id") or "")
    store.set_job_resource_id(job_id, result["asset_version_id"])
    logger.info(
        "asset import job completed job=%s org=%s asset=%s version=%s",
        job_id,
        organization_id,
        result["asset_id"],
        result["asset_version_id"],
    )


register_handler(JOB_KIND, handle_job)
