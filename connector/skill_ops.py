"""로컬 스킬 관리 ops 실행기 — workmateboard skill_bridge ops부 포팅.

서버(/api/v1/connectors/self/skill-ops*)가 큐잉한 op를 커넥터
credential로 폴링해 이 머신의 스킬 디렉터리(AGENTCENTER_SKILL_DIRS와
동일 규약)에 실행하고 결과를 보고한다. 서버는 호스트 FS에 접근할 수
없으므로 모든 변경은 이 실행기를 통해서만 일어난다.

op 종류:

- ``set_enabled`` — ``<root>/.disabled/<name>`` 이동으로 활성/비활성 토글
- ``read_file`` — 스킬 내 파일 읽기(512KB, 텍스트만)
- ``write_file`` — 스킬 내 파일 쓰기(512KB, 기존 파일은 .bak 백업)
- ``install_git`` — https git clone → SKILL.md 포함 트리를 스킬로 설치
- ``upload`` — 파일 목록 payload로 스킬 설치(파일 수·합계 크기 상한)
- ``uninstall`` — ``<root>/.trash/<name>-<ts>`` 이동(삭제 아님)

경로 안전: 모든 쓰기/읽기는 ``_safe_join``/``_child_dir``/
``_valid_skill_name``으로 스킬 디렉터리 이탈(``..``, 절대경로,
심볼릭 링크)을 차단한다 — jobMate 원본과 동일 규칙.

외부 의존성: stdlib + git CLI 서브프로세스만 사용한다.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from connector.skill_actions import _check_tree_limits
from connector.skill_inventory import parse_skill_dirs_env

logger = logging.getLogger("agentcenter.skill_ops")

GIT_TIMEOUT = 120.0
READ_MAX_BYTES = 512 * 1024
WRITE_MAX_BYTES = 512 * 1024
UPLOAD_MAX_FILES = 200
# 스킬 디렉터리명 — 단일 경로 세그먼트만 허용(name 경로 탈출 차단).
_SKILL_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
# install_git 기본 허용 호스트 — 서버와 동일하게 env로 확장 가능.
_GIT_HOSTS_ENV = "AGENTCENTER_SKILL_GIT_HOSTS"
_DEFAULT_GIT_HOSTS = frozenset({"github.com"})
# pending 폴링 한 사이클 처리 상한 — 대량 큐가 수집 루프를 굶기지 않게.
_MAX_PENDING_PER_CYCLE = 10
# 서버 pending 응답의 op 목록 키 — 계약은 "ops", 구형/변형은 "items" 허용.
_PENDING_KEYS = ("ops", "items")


def _safe_join(root: Path, rel: str) -> Path | None:
    """스킬 디렉터리 내부 경로 해석 — 탈출/절대경로/.. 차단."""
    rel = rel.strip().replace("\\", "/")
    if not rel or rel.startswith("/") or "\x00" in rel:
        return None
    parts = PurePosixPath(rel).parts
    if not parts or any(seg in ("..", "") for seg in parts):
        return None
    base = root.resolve()
    target = (base / Path(*parts)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target


def _valid_skill_name(name: str) -> bool:
    """스킬명 검증 — 경로 구분자/.. /빈 문자열/점 시작 이름 거부."""
    return bool(_SKILL_NAME_RE.fullmatch(name)) and not name.startswith(".")


def _child_dir(parent: Path, name: str) -> Path | None:
    """parent/name을 resolve해 parent 직속인지 확인 — 심볼릭 링크 이탈 차단."""
    base = parent.resolve()
    cand = (base / name).resolve()
    return cand if cand.parent == base else None


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _allowed_git_hosts() -> set[str]:
    hosts = set(_DEFAULT_GIT_HOSTS)
    for h in os.environ.get(_GIT_HOSTS_ENV, "").split(","):
        h = h.strip().lower()
        if h:
            hosts.add(h)
    return hosts


class SkillOpsEngine:
    """스킬 디렉터리에 대한 op 실행 — 디렉터리 해석 + FS 변경만 담당.

    dirs는 ``{source_id: root}`` — scan과 동일 규약
    (parse_skill_dirs_env 결과). 모든 op 실패는 SkillOpsError 또는
    ValueError로 보고되고, 호출부가 result POST로 변환한다."""

    def __init__(self, dirs: dict[str, Path] | None = None) -> None:
        self._dirs = dirs if dirs is not None else parse_skill_dirs_env()

    # ---- 공통 탐색 -------------------------------------------------------

    def _find_skill_dir(self, source_id: str, name: str) -> Path | None:
        """(enabled/disabled 무관) 스킬 디렉터리 탐색 — 없으면 None."""
        root = self._dirs.get(source_id)
        if root is None or not _valid_skill_name(name):
            return None
        for sub in (root, root / ".disabled"):
            cand = _child_dir(sub, name)
            if cand is not None and cand.is_dir():
                return cand
        return None

    def _resolve_in_skill(self, skill_dir: Path, rel: str) -> Path | None:
        return _safe_join(skill_dir, rel)

    # ---- git -------------------------------------------------------------

    def _git(self, *args: str, cwd: Path | None = None) -> tuple[int, str]:
        git = shutil.which("git")
        if not git:
            return 127, "git not found"
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_ASKPASS"] = ""
        try:
            proc = subprocess.run(  # noqa: S603 - 고정 argv, url/ref는 서버 검증
                [git, *args],
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT,
                cwd=str(cwd) if cwd else None,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return 1, f"git failed: {type(e).__name__}"
        return proc.returncode, (proc.stderr or proc.stdout or "").strip()[:500]

    # ---- op 핸들러 ---------------------------------------------------------

    def _op_set_enabled(self, p: dict[str, Any]) -> dict[str, Any]:
        root = self._dirs.get(str(p.get("source_id") or ""))
        name = str(p.get("name") or "")
        enabled = bool(p.get("enabled"))
        if root is None:
            raise ValueError("unknown source_id")
        if not _valid_skill_name(name):
            raise ValueError("invalid skill name")
        disabled = root / ".disabled"
        if enabled:
            src = _child_dir(disabled, name)
            dst = _child_dir(root, name)
        else:
            src = _child_dir(root, name)
            dst = _child_dir(disabled, name)
        if src is None or dst is None:
            raise ValueError("skill path escapes source root")
        if not src.is_dir():
            raise ValueError(f"skill not found: {name}")
        if dst.exists():
            raise ValueError(f"target already exists: {dst.name}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        return {"moved": name, "enabled": enabled}

    def _op_read_file(self, p: dict[str, Any]) -> dict[str, Any]:
        skill = self._find_skill_dir(str(p.get("source_id") or ""), str(p.get("name") or ""))
        if skill is None:
            raise ValueError("skill not found")
        target = self._resolve_in_skill(skill, str(p.get("path") or ""))
        if target is None or not target.is_file():
            raise ValueError("invalid path or not a file")
        data = target.read_bytes()[: READ_MAX_BYTES + 1]
        if len(data) > READ_MAX_BYTES:
            raise ValueError("file exceeds 512KB")
        if _looks_binary(data):
            raise ValueError("binary file")
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("file is not utf-8 text") from None
        return {"content": content, "path": str(p.get("path"))}

    def _op_write_file(self, p: dict[str, Any]) -> dict[str, Any]:
        skill = self._find_skill_dir(str(p.get("source_id") or ""), str(p.get("name") or ""))
        if skill is None:
            raise ValueError("skill not found")
        target = self._resolve_in_skill(skill, str(p.get("path") or ""))
        if target is None:
            raise ValueError("invalid path")
        content = str(p.get("content") or "")
        data = content.encode("utf-8")
        if len(data) > WRITE_MAX_BYTES:
            raise ValueError("content exceeds 512KB")
        backup = False
        if target.exists():
            try:
                shutil.copy2(target, target.with_suffix(target.suffix + ".bak"))
                backup = True
            except OSError as e:
                raise ValueError(f"backup failed: {type(e).__name__}") from e
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"written": str(p.get("path")), "backup": backup}

    def _op_install_git(self, p: dict[str, Any]) -> dict[str, Any]:
        root = self._dirs.get(str(p.get("source_id") or ""))
        url = str(p.get("url") or "")
        ref = str(p.get("ref") or "").strip()
        want_name = str(p.get("name") or "").strip()
        if root is None:
            raise ValueError("unknown source_id")
        if not url.startswith("https://"):
            raise ValueError("url must be https")
        # SSRF 방지 — git clone 대상 호스트를 allowlist로 재검증한다.
        # 내부망/루프백/메타데이터 호스트로의 clone을 여기서 차단한다.
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        if host not in _allowed_git_hosts():
            raise ValueError("git host not allowed")
        if parsed.port not in (None, 443):
            raise ValueError("git port not allowed")
        # git 옵션 주입(ref 선행 '-') 차단 — 서버도 검증하지만 이중 방어.
        if ref and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", ref):
            raise ValueError("invalid ref")
        root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="agentcenter-skill-"))
        try:
            args = ["clone", "--depth", "1"]
            if ref:
                args += ["--branch", ref]
            args += [url, str(tmp / "repo")]
            code, out = self._git(*args)
            if code != 0:
                raise ValueError(f"git clone failed: {out or f'exit {code}'}")
            repo_dir = tmp / "repo"
            # 압축 해제/clone 트리 상한 — 대형 레포의 디스크 고갈 방지
            # (skill_actions._check_tree_limits와 동일 상한 공유).
            _check_tree_limits(repo_dir)
            # SKILL.md 위치 탐색 — repo 루트 또는 단일 최상위 하위 디렉터리.
            skill_root = repo_dir if (repo_dir / "SKILL.md").is_file() else None
            if skill_root is None:
                subs = [
                    d
                    for d in repo_dir.iterdir()
                    if d.is_dir() and not d.name.startswith(".") and not d.is_symlink()
                ]
                with_md = [d for d in subs if (d / "SKILL.md").is_file()]
                if len(with_md) == 1:
                    skill_root = with_md[0]
            if skill_root is None:
                raise ValueError("no SKILL.md found in cloned repo")
            if want_name:
                if not _valid_skill_name(want_name):
                    raise ValueError("invalid skill name")
                name = want_name
            else:
                name = skill_root.name
                if not _valid_skill_name(name):
                    raise ValueError("invalid skill name")
            dest = root / name
            n = 2
            while dest.exists() or dest.is_symlink():
                dest = root / f"{name}-{n}"
                n += 1
            if skill_root == repo_dir:
                # repo 전체가 스킬 — .git을 제외하고 내용만 이동한다.
                dest.mkdir(parents=True, exist_ok=False)
                for item in repo_dir.iterdir():
                    if item.name == ".git":
                        continue
                    shutil.move(str(item), dest / item.name)
            else:
                shutil.move(str(skill_root), str(dest))
            return {"installed": dest.name, "source": "git"}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _op_upload(self, p: dict[str, Any]) -> dict[str, Any]:
        root = self._dirs.get(str(p.get("source_id") or ""))
        name = str(p.get("name") or "")
        files = p.get("files")
        if root is None or not name or not isinstance(files, list):
            raise ValueError("invalid upload payload")
        if not _valid_skill_name(name):
            raise ValueError("invalid skill name")
        if len(files) > UPLOAD_MAX_FILES:
            raise ValueError("too many files")
        dest_root = _child_dir(root, name)
        if dest_root is None:
            raise ValueError("skill path escapes source root")
        # dest_root 자체가 심볼릭 링크면 쓰지 않는다(경로 이탈 방지).
        if (root.resolve() / name).is_symlink():
            raise ValueError("skill path is a symlink")
        dest_root.mkdir(parents=True, exist_ok=True)
        written = 0
        total = 0
        for f in files:
            if not isinstance(f, dict):
                raise ValueError("invalid file entry")
            rel = str(f.get("path") or "")
            content = f.get("content")
            if not isinstance(content, str):
                raise ValueError("file content must be text")
            target = _safe_join(dest_root, rel)
            if target is None:
                raise ValueError(f"unsafe path: {rel[:80]}")
            data = content.encode("utf-8")
            total += len(data)
            if total > READ_MAX_BYTES:
                raise ValueError("upload exceeds 512KB")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            written += 1
        return {"installed": name, "files": written}

    def _op_uninstall(self, p: dict[str, Any]) -> dict[str, Any]:
        skill = self._find_skill_dir(str(p.get("source_id") or ""), str(p.get("name") or ""))
        root = self._dirs.get(str(p.get("source_id") or ""))
        if skill is None or root is None:
            raise ValueError("skill not found")
        trash = root / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        dest = trash / f"{skill.name}-{ts}"
        n = 2
        while dest.exists():
            dest = trash / f"{skill.name}-{ts}-{n}"
            n += 1
        skill.rename(dest)
        return {"trashed": dest.name}

    # ---- 디스패치 ---------------------------------------------------------

    def run_op(self, op_row: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str | None]:
        """op 1건 실행 — (status, result, error)."""
        op = str(op_row.get("op") or "")
        payload = op_row.get("payload") or {}
        if not isinstance(payload, dict):
            return "failed", None, "invalid payload"
        handler: Callable[[dict[str, Any]], dict[str, Any]] | None = {
            "set_enabled": self._op_set_enabled,
            "read_file": self._op_read_file,
            "write_file": self._op_write_file,
            "install_git": self._op_install_git,
            "upload": self._op_upload,
            "uninstall": self._op_uninstall,
        }.get(op)
        if handler is None:
            return "failed", None, f"unknown op: {op}"
        try:
            return "done", handler(payload), None
        except Exception as e:
            logger.warning("skill op %s failed: %s", op_row.get("id"), e)
            return "failed", None, str(e)[:500]


class SkillOpsRunner:
    """서버 ops 큐 폴링 → 실행 → result 보고.

    http는 CollectorHTTP(또는 get_json/post_json을 제공하는 호환 객체).
    ops는 머신 스코프라 claim_token CAS가 없다 — 서버가 queued→running
    전이를 result 보고 시점에 처리한다. 한 사이클에 최대
    _MAX_PENDING_PER_CYCLE건만 처리한다."""

    def __init__(
        self,
        http: Any,
        *,
        engine: SkillOpsEngine | None = None,
    ) -> None:
        self._http = http
        self._engine = engine if engine is not None else SkillOpsEngine()
        # 마지막 poll_once가 관측한 pending 큐 깊이 — status reporter가
        # 큐 요약을 보고할 때 사용. 미수집/응답 깨짐이면 None(0이 아님).
        self.last_pending: int | None = None

    def _get(self, path: str) -> dict[str, Any] | None:
        get = getattr(self._http, "get_json", None)
        if get is not None:
            return get(path)
        return None

    def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        post = getattr(self._http, "post_json", None)
        if post is not None:
            return post(path, payload)
        return 0, None

    def poll_once(self) -> dict[str, int]:
        """pending 조회 → 순차 실행·보고. {"done": n, "failed": n} 반환."""
        data = self._get("/api/v1/connectors/self/skill-ops/pending")
        if not isinstance(data, dict):
            self.last_pending = None
            return {"done": 0, "failed": 0}
        ops = None
        for key in _PENDING_KEYS:
            cand = data.get(key)
            if isinstance(cand, list):
                ops = cand
                break
        if ops is None:
            self.last_pending = None
            return {"done": 0, "failed": 0}
        self.last_pending = len(ops)
        counts = {"done": 0, "failed": 0}
        for row in ops[:_MAX_PENDING_PER_CYCLE]:
            if not isinstance(row, dict):
                continue
            op_id = str(row.get("id") or "")
            if not op_id:
                continue
            status, result, error = self._engine.run_op(row)
            body: dict[str, Any] = {"status": status}
            if result is not None:
                body["result"] = result
            if error:
                body["error"] = error
            code, _resp = self._post(f"/api/v1/connectors/self/skill-ops/{op_id}/result", body)
            if code == 200:
                counts[status] += 1
            else:
                logger.warning("skill op result POST failed id=%s http=%s", op_id, code)
        return counts
