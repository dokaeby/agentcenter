"""수집기 원클릭 설치 스크립트 생성.

브라우저에서 내려받은 파일을 더블클릭(또는 실행)하면 수집기 바이너리를
GitHub Releases에서 받아 enroll하고 로그인 서비스로 등록한다. 설치 키는
스크립트에 1회 포함되며 설치 성공 후 스크립트가 스스로 삭제된다.

토큰·URL은 셸/배치 메타문자를 포함하지 않는 형식만 허용해 주입을 막고,
허용 후에도 각 언어의 인용 규칙으로 한 번 더 감싼다.
"""

from __future__ import annotations

import os
import re

# 릴리스 태그/에셋은 한 곳에서 관리 — 새 릴리스 시 env로 덮어쓸 수 있다.
_RELEASE = os.environ.get("AGENTCENTER_COLLECTOR_RELEASE", "collector-v0.1.3")
_ASSET_BASE = (
    f"https://github.com/dokaeby/agentcenter/releases/download/{_RELEASE}"
)
_ASSETS = {
    ("macos", ""): f"{_ASSET_BASE}/agentcenter-collector-macos-universal",
    ("windows", ""): f"{_ASSET_BASE}/agentcenter-collector-windows-x86_64.exe",
    ("linux", "x64"): f"{_ASSET_BASE}/agentcenter-collector-linux-x86_64",
    ("linux", "arm"): f"{_ASSET_BASE}/agentcenter-collector-linux-aarch64",
}

_OSES = {"macos", "windows", "linux"}
_ARCHES = {"x64", "arm"}
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{8,128}")
# Windows .cmd는 %·&·()·! 등을 파싱 시점에 확장하므로 두 셸 모두에서 안전한
# 문자만 허용한다. base URL에는 쿼리·프래그먼트가 필요 없다.
_URL_RE = re.compile(r"https?://[A-Za-z0-9._:/-]+")
_RELEASE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")


def validate_base_url(base_url: str) -> str:
    """설치 스크립트에 안전하게 넣을 수 있는 서버 URL만 허용."""
    base = (base_url or "").rstrip("/")
    if not _URL_RE.fullmatch(base):
        raise ValueError("base_url is not an allowed http(s) URL")
    return base


def asset_url(os_name: str, arch: str = "") -> str | None:
    """플랫폼별 수집기 에셋 URL — 지원하지 않으면 None."""
    if not _RELEASE_RE.fullmatch(_RELEASE):
        return None
    if os_name == "linux":
        arch = arch if arch in _ARCHES else "x64"
    else:
        arch = ""
    return _ASSETS.get((os_name, arch))


def _safe(base_url: str, token: str) -> tuple[str, str]:
    base = validate_base_url(base_url)
    if not _TOKEN_RE.fullmatch(token):
        raise ValueError("token contains unsupported characters")
    return base, token


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _posix_script(base: str, token: str, asset: str) -> str:
    return f"""#!/bin/sh
# AgentCenter 수집기 — 더블클릭하면 서버 등록과 로그인 서비스 등록까지 끝난다.
set -eu
trap 'rm -f -- "$0"' EXIT HUP INT TERM
BASE={_sh_quote(base)}
TOKEN={_sh_quote(token)}
BIN_DIR="$HOME/.agentcenter/bin"
BIN="$BIN_DIR/agentcenter-collector"
mkdir -p "$BIN_DIR"
echo "==> 수집기 다운로드 ($(uname -s) $(uname -m))"
curl -fsSL --retry 3 -o "$BIN.part" {_sh_quote(asset)}
mv "$BIN.part" "$BIN"
chmod +x "$BIN"
xattr -d com.apple.quarantine "$BIN" 2>/dev/null || true
echo "==> 관제센터 등록"
"$BIN" enroll --url "$BASE" --token "$TOKEN"
echo "==> 로그인 서비스 등록"
"$BIN" install-service
echo "==> 설치 완료. 관제센터 인프라 화면에서 새 머신을 확인하세요."
"""


def _windows_script(base: str, token: str, asset: str) -> str:
    ps_line = (
        'powershell -NoProfile -ExecutionPolicy Bypass -Command '
        f"\"Invoke-WebRequest -UseBasicParsing -Uri '{asset}' -OutFile '%EXE%'\""
    )
    return f"""@echo off
setlocal
rem AgentCenter 수집기 — 더블클릭하면 서버 등록과 로그온 작업 등록까지 끝난다.
set "BASE={base}"
set "TOKEN={token}"
set "DIR=%LOCALAPPDATA%\\agentcenter\\bin"
set "EXE=%DIR%\\agentcenter-collector.exe"
if not exist "%DIR%" mkdir "%DIR%"
echo ==^> 수집기 다운로드
{ps_line}
if errorlevel 1 goto fail
echo ==^> 관제센터 등록
"%EXE%" enroll --url "%BASE%" --token "%TOKEN%"
if errorlevel 1 goto fail
echo ==^> 로그온 작업 등록
"%EXE%" install-service
if errorlevel 1 goto fail
del "%~f0"
echo ==^> 설치 완료. 관제센터 인프라 화면에서 새 머신을 확인하세요.
pause
exit /b 0
:fail
del "%~f0" 2>nul
echo 설치 실패 - 위 오류를 관리자에게 전달하세요.
pause
exit /b 1
"""


def build_installer(
    os_name: str, base_url: str, token: str, arch: str = ""
) -> tuple[str, str, str]:
    """(파일명, MIME, 스크립트 본문) — 지원하지 않는 플랫폼은 ValueError."""
    if os_name not in _OSES:
        raise ValueError("unsupported os")
    asset = asset_url(os_name, arch)
    if asset is None:
        raise ValueError("unsupported platform")
    base, token = _safe(base_url, token)
    if os_name == "windows":
        return (
            "install-agentcenter-collector.cmd",
            "text/plain; charset=utf-8",
            _windows_script(base, token, asset),
        )
    suffix = "command" if os_name == "macos" else "sh"
    return (
        f"install-agentcenter-collector.{suffix}",
        "text/x-shellscript; charset=utf-8",
        _posix_script(base, token, asset),
    )
