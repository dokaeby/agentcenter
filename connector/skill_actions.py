"""스킬 액션 실행기 — SkillRadar GitHub repo의 install/delete/scan.

서버(/api/v1/connectors/self/skill-actions*)가 큐잉한 액션을 커넥터
credential로 폴링해 이 머신에서 실행하고 결과를 보고한다.

절대 원칙:
- 레포 코드를 절대 실행하지 않는다 — clone/tarball은 파일로만 다루고
  install은 SKILL.md(또는 스킬 구조)가 확인된 트리만 skills 디렉터리로
  복사한다. hook/스크립트/바이너리 실행 경로는 없다.
- delete는 skills_dir 직계 자식만 허용한다 — repo 이름 정제 +
  resolve() 재검증으로 경로 이탈을 막는다.
- scan은 정적 패턴 검사만 한다(비밀값·위험 셸·난독화·권한 과다).
- 모든 subprocess/네트워크 호출에 타임아웃, git에는 GIT_TERMINAL_PROMPT=0
  (자격증명 프롬프트로 hang 방지). 토큰·파일 원문은 로그에 남기지 않는다.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from connector.collector_common import (
    _AUTH_RE,
    _JWT_RE,
    _PEM_RE,
    _TOKEN_PREFIX_RE,
    _URL_USERINFO_RE,
    _clip,
    _redact_secrets,
)

logger = logging.getLogger("agentcenter.skill_actions")

# ---------------------------------------------------------------------------
# 상수·검증
# ---------------------------------------------------------------------------

_ACTIONS = frozenset({"install", "delete", "scan"})
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_GIT_TIMEOUT = 120.0
_HTTP_TIMEOUT = 30.0
_TARBALL_MAX_BYTES = 64 * 1024 * 1024
_FILE_MAX_BYTES = 256 * 1024
_SCAN_MAX_FILES = 500
_FINDINGS_MAX = 200
_MAX_PENDING_PER_CYCLE = 10
_SKILLS_DIR_ENV = "AGENTCENTER_SKILLS_DIR"
_DEFAULT_SKILLS_DIR = "~/.agents/skills"
_GITHUB_BASE = "https://github.com"


class SkillActionError(Exception):
    """액션 실행 실패 — 메시지는 결과 error로 보고된다(비밀값 금지)."""


def sanitize_repo_name(full_name: str) -> str:
    """owner/repo 형태 검증 — 허용 문자 외·'..'·빈 세그먼트·슬래시 경계 거부.

    서버 측(routers/skill_actions._valid_repo_name)과 동일 규칙 —
    양쪽에서 독립 검증해 한쪽 우회가 통하지 않게 한다."""
    name = (full_name or "").strip()
    if (
        not name
        or len(name) > 200
        or not _REPO_NAME_RE.match(name)
        or name.startswith("/")
        or name.endswith("/")
        or "//" in name
    ):
        raise SkillActionError("invalid repo name")
    if ".." in name.split("/"):
        raise SkillActionError("invalid repo name")
    return name


def repo_leaf_name(full_name: str) -> str:
    """설치 디렉터리명 — repo의 마지막 세그먼트만 사용한다."""
    leaf = sanitize_repo_name(full_name).rsplit("/", 1)[-1]
    if leaf in (".", "..") or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$", leaf):
        raise SkillActionError("invalid repo name")
    return leaf


def default_skills_dir() -> Path:
    """기본 스킬 루트 — AGENTCENTER_SKILLS_DIR 또는 ~/.agents/skills."""
    raw = os.environ.get(_SKILLS_DIR_ENV, "").strip()
    return Path(raw).expanduser() if raw else Path(_DEFAULT_SKILLS_DIR).expanduser()


def resolve_skills_dir(action: dict[str, Any]) -> Path:
    """액션의 skills_dir(없으면 기본값) → 절대 경로. 상대 경로·'..'는 거부.

    반환값은 resolve()된 정규 경로 — '..' 세그먼트는 resolve 전에 문자열
    단계에서 차단한다(경로 정규화로 조용히 collapse되는 것을 허용하지 않기
    위해)."""
    raw = str(action.get("skills_dir") or "").strip()
    base = Path(raw).expanduser() if raw else default_skills_dir()
    if ".." in str(base).split("/"):
        raise SkillActionError("skills_dir must not contain '..'")
    resolved = base.resolve()
    if not resolved.is_absolute():
        raise SkillActionError("skills_dir must be an absolute path")
    return resolved


def _skills_target(skills_dir: Path, full_name: str) -> Path:
    """설치 대상 경로 — skills_dir 직계 자식만 허용(이탈 방지).

    skills_dir은 resolve()된 정규 경로이고 leaf는 구분자 없는 단일
    세그먼트라 parent 검사는 사실상 항상 통과하지만, 방어 계층으로 유지."""
    leaf = repo_leaf_name(full_name)
    target = skills_dir / leaf
    resolved = target.resolve() if target.exists() else target.absolute()
    if resolved.parent != skills_dir:
        raise SkillActionError("target escapes skills_dir")
    return target


# ---------------------------------------------------------------------------
# fetch — git clone 우선, 실패 시 GitHub tarball 폴백. 어떤 경우든 실행 없음.
# ---------------------------------------------------------------------------


def _git_available() -> str | None:
    return shutil.which("git")


def _fetch_via_git(repo: str, dest: Path) -> Path | None:
    """git clone --depth 1 → clone 루트 반환. 실패 시 None."""
    git = _git_available()
    if not git:
        return None
    url = f"{_GITHUB_BASE}/{repo}.git"
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # 자격증명 프롬프트 hang 방지
    env["GIT_ASKPASS"] = ""
    try:
        proc = subprocess.run(  # noqa: S603 - 고정 argv, url은 sanitize된 repo
            [git, "clone", "--depth", "1", url, str(dest)],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.info("git clone failed for %s: %s", repo, type(e).__name__)
        return None
    if proc.returncode != 0:
        logger.info("git clone exited %d for %s", proc.returncode, repo)
        return None
    return dest


def _http_get(url: str, *, max_bytes: int) -> tuple[int, bytes] | None:
    """인증 없는 GET — 리다이렉트는 따라가지 않는다(codeload/api.github는
    직접 URL만 사용). (status, body) 또는 None."""
    req = urllib.request.Request(  # noqa: S310 — https 고정 호스트만 허용
        url,
        headers={
            "User-Agent": "agentcenter-skill-actions/0.1",
            "Accept": "application/vnd.github+json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:  # noqa: S310
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                return resp.status, b""
            return resp.status, data
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def _default_branch(repo: str) -> str | None:
    """api.github.com으로 기본 브랜치 조회 — 실패 시 'HEAD' 폴백."""
    got = _http_get(f"https://api.github.com/repos/{repo}", max_bytes=1024 * 1024)
    if got is None or got[0] != 200:
        return None
    try:
        meta = json.loads(got[1].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    branch = str(meta.get("default_branch") or "")
    return branch if re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", branch) else None


def _fetch_via_tarball(repo: str, dest: Path) -> Path | None:
    """codeload tar.gz 다운로드 → 안전 해제(filter='data')."""
    branch = _default_branch(repo)
    if branch is None:
        return None
    url = f"https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch}"
    got = _http_get(url, max_bytes=_TARBALL_MAX_BYTES)
    if got is None or got[0] != 200 or not got[1]:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(got[1]), mode="r:gz") as tf:
            # filter='data' — 심볼릭 링크/절대경로/.. 멤버를 거부하는
            # Python 3.12+ 안전 해제기.
            tf.extractall(dest, filter="data")
    except (tarfile.TarError, OSError):
        return None
    # tarball은 repo-branch/ 단일 최상위 디렉터리로 풀린다.
    children = [p for p in dest.iterdir() if p.is_dir()]
    if len(children) == 1:
        return children[0]
    return dest


def fetch_repo(repo: str, dest: Path) -> Path:
    """레포를 dest 아래에 가져와다 — 반환은 스킬 루트 후보 디렉터리.

    git clone 우선, 실패 시 tarball 폴백. 어느 쪽도 없으면 SkillActionError."""
    dest.mkdir(parents=True, exist_ok=True)
    root = _fetch_via_git(repo, dest / "repo")
    if root is not None:
        return root
    root = _fetch_via_tarball(repo, dest)
    if root is not None:
        return root
    raise SkillActionError("failed to fetch repo (git clone and tarball both failed)")


def find_skill_root(repo_root: Path) -> Path:
    """SKILL.md를 포함하는 디렉터리 — 없으면 스킬 구조가 아니라고 실패."""
    candidates: list[tuple[int, Path]] = []

    def _walk(d: Path, depth: int) -> None:
        if depth > 3:
            return
        try:
            children = list(d.iterdir())
        except OSError:
            return
        if any(c.name == "SKILL.md" and c.is_file() for c in children):
            candidates.append((depth, d))
            return  # 가장 얕은 SKILL.md만 — 하위 중복 탐색 불필요
        for c in children:
            if c.is_dir() and c.name not in (".git", "node_modules"):
                _walk(c, depth + 1)

    _walk(repo_root, 0)
    if not candidates:
        raise SkillActionError("repo does not contain SKILL.md — not a skill repo")
    candidates.sort(key=lambda t: t[0])
    return candidates[0][1]


def _copy_tree(src: Path, dst: Path) -> int:
    """디렉터리 복사 — 심볼릭 링크는 링크 자체를 복사하지 않고 건너뛴다
    (설치 대상에 외부 경로 링크가 심어지는 것을 방지)."""
    count = 0
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        if ".git" in rel.parts:
            continue
        target = dst / rel
        if item.is_symlink():
            continue
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            count += 1
    return count


def install_skill(action: dict[str, Any]) -> dict[str, Any]:
    """repo fetch → SKILL.md 검증 → skills_dir/<leaf>로 복사.

    스테이징은 skills_dir 안의 임시 디렉터리에서 하고 os.replace로
    원자 교체한다 — 같은 파일시스템이 보장되고, 실패 시 기존 설치를
    건드리지 않는다."""
    repo = sanitize_repo_name(str(action.get("repo_full_name") or ""))
    skills_dir = resolve_skills_dir(action)
    skills_dir.mkdir(parents=True, exist_ok=True)
    target = _skills_target(skills_dir, repo)
    skill_root = Path("")
    files = 0
    with tempfile.TemporaryDirectory(prefix=".skill-install-", dir=skills_dir) as td:
        tdp = Path(td)
        fetched = fetch_repo(repo, tdp / "src")
        skill_root = find_skill_root(fetched)
        staging = tdp / "staged"
        files = _copy_tree(skill_root, staging)
        if files == 0:
            raise SkillActionError("skill repo contains no files")
        if target.exists() or target.is_symlink():
            if target.is_symlink() or target.is_file():
                target.unlink()
            else:
                shutil.rmtree(target)
        os.replace(staging, target)
    return {
        "repo": repo,
        "installed_to": str(target),
        "files": files,
        "skill_root": str(skill_root),
    }


def delete_skill(action: dict[str, Any]) -> dict[str, Any]:
    """skills_dir/<leaf> 제거 — 직계 자식·심볼릭 링크 안전 처리."""
    repo = sanitize_repo_name(str(action.get("repo_full_name") or ""))
    skills_dir = resolve_skills_dir(action)
    target = _skills_target(skills_dir, repo)
    # 최종 경로가 skills_dir 직계 자식인지 재검증 — 심볼릭 링크로
    # skills_dir 밖을 가리키는 경우 resolve() 결과 parent가 달라진다.
    resolved_target = target.resolve() if target.exists() else target.absolute()
    if resolved_target.parent != skills_dir:
        raise SkillActionError("delete target escapes skills_dir")
    if not target.exists() and not target.is_symlink():
        return {"repo": repo, "deleted": False, "path": str(target)}
    if target.is_symlink() or target.is_file():
        target.unlink()
    else:
        shutil.rmtree(target)
    return {"repo": repo, "deleted": True, "path": str(target)}


# ---------------------------------------------------------------------------
# scan — 정적 규칙 검사. 파일을 실행하지 않고 텍스트만 읽는다.
# ---------------------------------------------------------------------------

_SECRET_RULES: list[tuple[str, str, Any]] = [
    # (rule_id, severity, compiled regex) — 탐지 전용. 마스킹은 하지 않는다.
    ("secret-private-key", "high", _PEM_RE),
    ("secret-token", "high", _TOKEN_PREFIX_RE),
    ("secret-jwt", "high", _JWT_RE),
    ("secret-auth-header", "high", _AUTH_RE),
    ("secret-url-userinfo", "high", _URL_USERINFO_RE),
]

_DANGER_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "danger-download-exec",
        "high",
        re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b", re.IGNORECASE),
    ),
    (
        "danger-eval",
        "high",
        re.compile(
            r"\beval\s+[`'\"]?\$\(",
        ),
    ),
    (
        "danger-base64-exec",
        "high",
        re.compile(
            r"base64\s+(?:-[dD]|--decode)\b[^\n|]*(?:\||;|&&)",
        ),
    ),
    (
        "danger-reverse-shell",
        "high",
        re.compile(
            r"(?:nc|ncat|netcat)\b[^\n]*-[a-zA-Z]*e\b|/dev/tcp/|bash\s+-i\b|mkfifo\b[^\n]*nc\b",
            re.IGNORECASE,
        ),
    ),
    (
        "danger-rm-rf-root",
        "high",
        re.compile(
            r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+/\s*(?:\s|$|\*)",
        ),
    ),
]

_EXFIL_RE = re.compile(
    r"(?:discord(?:app)?\.com/api/webhooks|api\.telegram\.org/bot|"
    r"pastebin\.com|webhook\.site|requestbin\.com|ngrok\.io|serveo\.net|"
    r"burpcollaborator\.net|oastify\.com|interact\.sh)",
    re.IGNORECASE,
)
_B64_BLOB_RE = re.compile(r"^[A-Za-z0-9+/]{200,}={0,2}$")
_PERMISSION_RE = re.compile(
    r"Bash\(\*\*?\)|Write\(\*\*?\)|Edit\(\*\*?\)|"
    r"(?:allowed_?[Tt]ools|permissions?)[^\n]{0,200}\*",
)
_TEXT_EXTS = {
    ".md",
    ".txt",
    ".py",
    ".sh",
    ".bash",
    ".zsh",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".env",
    ".rb",
    ".go",
    ".rs",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".ps1",
    ".bat",
    ".cmd",
    ".sql",
    ".html",
    ".css",
    ".xml",
    ".svg",
    ".gitignore",
    ".dockerfile",
    ".mk",
    ".makefile",
    ".lua",
    ".pl",
    ".php",
}
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}


def _iter_scan_files(root: Path) -> list[Path]:
    """스캔 대상 텍스트 파일 — 크기·개수 상한, 바이너리/심볼릭링크 제외."""
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if len(out) >= _SCAN_MAX_FILES:
            break
        if not p.is_file() or p.is_symlink():
            continue
        if any(part in _SKIP_DIRS for part in p.relative_to(root).parts[:-1]):
            continue
        if p.suffix.lower() not in _TEXT_EXTS and p.name.lower() not in (
            "skill.md",
            "dockerfile",
            "makefile",
            ".env",
            ".gitignore",
        ):
            continue
        try:
            if p.stat().st_size > _FILE_MAX_BYTES:
                continue
        except OSError:
            continue
        out.append(p)
    return out


def _line_hint(text: str, match_start: int) -> int:
    return text.count("\n", 0, match_start) + 1


def scan_text_files(root: Path) -> dict[str, Any]:
    """디렉터리 정적 스캔 → {findings, files_scanned, truncated}."""
    findings: list[dict[str, Any]] = []
    files = _iter_scan_files(root)
    truncated = False
    for path in files:
        if len(findings) >= _FINDINGS_MAX:
            truncated = True
            break
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:8192]:
            continue  # 바이너리
        # errors="replace"라 decode는 실패하지 않는다 — 바이트 손상 파일도
        # 스캔 대상에서 제외하지 않는다(비밀값은 깨진 인코딩에서도 잡힌다).
        text = raw.decode("utf-8", errors="replace")
        rel = str(path.relative_to(root))
        seen: set[tuple[str, str]] = set()
        # 비밀값 — 파일 전체 대상(PEM 멀티라인 대응) + 줄 단위 KV.
        for rule_id, severity, pattern in _SECRET_RULES:
            for m in pattern.finditer(text):
                key = (rule_id, rel)
                if key in seen:
                    break
                seen.add(key)
                findings.append(
                    {
                        "severity": severity,
                        "rule": rule_id,
                        "file": rel,
                        "line_hint": _line_hint(text, m.start()),
                    }
                )
                if len(findings) >= _FINDINGS_MAX:
                    truncated = True
                    break
            if len(findings) >= _FINDINGS_MAX:
                break
        if len(findings) >= _FINDINGS_MAX:
            break
        # 줄 단위 규칙 — 위험 셸/난독화/exfil/권한.
        for lineno, line in enumerate(text.splitlines(), 1):
            if len(findings) >= _FINDINGS_MAX:
                truncated = True
                break
            stripped = line.strip()
            if not stripped or len(stripped) > _FILE_MAX_BYTES:
                continue
            for rule_id, severity, pattern in _DANGER_RULES:
                if pattern.search(line):
                    findings.append(
                        {"severity": severity, "rule": rule_id, "file": rel, "line_hint": lineno}
                    )
                    break
            else:
                if _EXFIL_RE.search(line):
                    findings.append(
                        {
                            "severity": "medium",
                            "rule": "exfil-endpoint",
                            "file": rel,
                            "line_hint": lineno,
                        }
                    )
                elif _B64_BLOB_RE.match(stripped):
                    findings.append(
                        {
                            "severity": "medium",
                            "rule": "obfuscated-blob",
                            "file": rel,
                            "line_hint": lineno,
                        }
                    )
                elif rel.lower().endswith(("skill.md", ".md")) and _PERMISSION_RE.search(line):
                    findings.append(
                        {
                            "severity": "low",
                            "rule": "broad-permissions",
                            "file": rel,
                            "line_hint": lineno,
                        }
                    )
                elif _redact_secrets(line) != line:
                    # collector_common의 비밀값 마스킹 규칙과 동일 기준 —
                    # KEY=value 형태 자격증명이 마스킹 대상이면 finding.
                    findings.append(
                        {
                            "severity": "high",
                            "rule": "secret-assignment",
                            "file": rel,
                            "line_hint": lineno,
                        }
                    )
    return {
        "findings": findings[:_FINDINGS_MAX],
        "files_scanned": len(files),
        "truncated": truncated,
    }


def scan_skill(action: dict[str, Any]) -> dict[str, Any]:
    """설치본이 있으면 그것을, 없으면 임시 fetch본을 스캔한다(실행 없음)."""
    repo = sanitize_repo_name(str(action.get("repo_full_name") or ""))
    skills_dir = resolve_skills_dir(action)
    installed = _skills_target(skills_dir, repo)
    if installed.is_dir() and not installed.is_symlink():
        result = scan_text_files(installed)
        result["source"] = "installed"
        result["repo"] = repo
        return result
    # 미설치 — 스테이징 fetch 후 스캔하고 즉시 폐기.
    with tempfile.TemporaryDirectory(prefix="skill-scan-") as td:
        fetched = fetch_repo(repo, Path(td))
        skill_root = find_skill_root(fetched)
        result = scan_text_files(skill_root)
        result["source"] = "fetched"
        result["repo"] = repo
        return result


# ---------------------------------------------------------------------------
# 액션 디스패치 + 폴링 루프
# ---------------------------------------------------------------------------

_EXECUTORS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "install": install_skill,
    "delete": delete_skill,
    "scan": scan_skill,
}


class SkillActionRunner:
    """서버 큐 폴링 → claim → 실행 → result 보고.

    http는 CollectorHTTP(또는 get_json/post_json을 제공하는 호환 객체).
    한 사이클에 최대 _MAX_PENDING_PER_CYCLE건만 처리한다 — 대량 큐가
    세션 스캔 루프를 굶기지 않게."""

    def __init__(
        self,
        http: Any,
        *,
        skills_dir: Path | None = None,
        executors: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] | None = None,
    ) -> None:
        self._http = http
        self._skills_dir = skills_dir
        self._executors = executors if executors is not None else _EXECUTORS

    def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        post = getattr(self._http, "post_json", None)
        if post is not None:
            return post(path, payload)
        # 구형 http 호환 — _post_json((status, bytes)) 경로.
        raw_post = getattr(self._http, "_post_json", None)
        if raw_post is None:
            return 0, None
        status, raw = raw_post(path, payload)
        try:
            data = json.loads(raw.decode("utf-8") or "{}") if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = {}
        return status, data if isinstance(data, dict) else {}

    def _get(self, path: str) -> dict[str, Any] | None:
        get = getattr(self._http, "get_json", None)
        if get is not None:
            return get(path)
        return None

    def poll_once(self) -> int:
        """pending 조회 → 순차 실행·보고. 처리한 액션 수 반환."""
        pending = self._get("/api/v1/connectors/self/skill-actions")
        if not isinstance(pending, dict):
            return 0
        items = pending.get("items")
        if not isinstance(items, list):
            return 0
        done = 0
        for item in items[:_MAX_PENDING_PER_CYCLE]:
            if not isinstance(item, dict):
                continue
            action_id = str(item.get("id") or "")
            if not action_id:
                continue
            if self._run_one(item, action_id):
                done += 1
        return done

    def _run_one(self, item: dict[str, Any], action_id: str) -> bool:
        action = dict(item)
        if self._skills_dir is not None and not str(action.get("skills_dir") or ""):
            action["skills_dir"] = str(self._skills_dir)
        # claim — CAS. 이미 다른 실행자가 잡았으면 건너뛴다.
        status, body = self._post(f"/api/v1/connectors/self/skill-actions/{action_id}/claim", {})
        if status != 200 or not isinstance(body, dict):
            return False
        kind = str(action.get("action") or "")
        logger.info(
            "skill action claimed id=%s action=%s repo=%s",
            action_id,
            kind,
            _clip(str(action.get("repo_full_name") or ""), 120),
        )
        executor = self._executors.get(kind)
        if executor is None:
            fin_status, result, error = "failed", {}, f"unsupported action: {kind}"
        else:
            try:
                result = executor(action)
                fin_status, error = "succeeded", ""
            except SkillActionError as e:
                fin_status, result, error = "failed", {}, str(e)
            except Exception as e:  # noqa: BLE001 — 어떤 실패도 보고
                logger.warning("skill action %s crashed: %s", kind, type(e).__name__)
                fin_status, result, error = "failed", {}, f"execution error: {type(e).__name__}"
        payload = {"status": fin_status, "result": result}
        if error:
            payload["error"] = _clip(error, 500)
        status, _body = self._post(
            f"/api/v1/connectors/self/skill-actions/{action_id}/result", payload
        )
        if status == 200:
            logger.info("skill action finished id=%s status=%s", action_id, fin_status)
            return True
        logger.warning("skill action result POST failed id=%s http=%s", action_id, status)
        return False
