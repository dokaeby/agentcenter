"""수집기 원클릭 설치 스크립트 생성.

브라우저에서 내려받은 파일을 더블클릭(또는 실행)하면 수집기 바이너리를
GitHub Releases에서 받아 enroll하고 로그인 서비스로 등록한다. 발급
시점에 조직 install key(`acik_`, TTL 1년)가 스크립트에 1회 포함되며
설치 성공 후 스크립트가 스스로 삭제된다(POSIX·Windows 모두 시도 —
Windows는 삭제 실패 시 파일에 키가 남을 수 있으니 수동 폐기 권장).

토큰·URL은 셸/배치 메타문자를 포함하지 않는 형식만 허용해 주입을 막고,
허용 후에도 각 언어의 인용 규칙으로 한 번 더 감싼다.
"""

from __future__ import annotations

import ipaddress
import os
import re
from urllib.parse import urlsplit

# 릴리스 태그/에셋은 한 곳에서 관리 — 새 릴리스 시 env로 덮어쓸 수 있다.
_PINNED_RELEASE = "collector-v0.1.10"
_RELEASE = os.environ.get("AGENTCENTER_COLLECTOR_RELEASE", _PINNED_RELEASE)
_ASSET_BASE = (
    f"https://github.com/dokaeby/agentcenter/releases/download/{_RELEASE}"
)
_ASSETS = {
    ("macos", ""): f"{_ASSET_BASE}/agentcenter-collector-macos-universal",
    ("windows", ""): f"{_ASSET_BASE}/agentcenter-collector-windows-x86_64.exe",
    ("linux", "x64"): f"{_ASSET_BASE}/agentcenter-collector-linux-x86_64",
    ("linux", "arm"): f"{_ASSET_BASE}/agentcenter-collector-linux-aarch64",
}
# 릴리스 에셋의 SHA-256을 서버 코드에 고정한다 — GitHub 에셋이 교체되어도
# 설치 스크립트가 실행하지 않는다(sha256은 릴리스 API digest와 대조해 기록).
# shortcut: 새 릴리스마다 이 맵을 갱신해야 한다; 미등록 에셋은 설치를 거부한다.
_ASSET_SHA256 = {
    "agentcenter-collector-macos-universal":
        "3c93e6395a2a1206834908fd8572a9310eabb2cff64346e261b5f9b35d6e6d6b",
    "agentcenter-collector-windows-x86_64.exe":
        "348f4e9c873439f0606287cef565f731166d869a87c0ed7f6f66ca5c39721c2d",
    "agentcenter-collector-linux-x86_64":
        "08c574de10b87ee60da891b49d7aaa37f88b39e78e5cde4fff8c894f3938e218",
    "agentcenter-collector-linux-aarch64":
        "dcc046f225a97fee45b117a672a227bae9b9e9fb59bc0d0672d14cefab096465",
}

_OSES = {"macos", "windows", "linux"}
_ARCHES = {"x64", "arm"}
# Windows .cmd는 %·&·()·! 등을 파싱 시점에 확장하므로 두 셸 모두에서 안전한
# 문자만 허용한다. base URL에는 쿼리·프래그먼트가 필요 없다.
_URL_RE = re.compile(r"https?://[A-Za-z0-9._:/-]+")
_RELEASE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
# install key 평문 형식 — 셸/배치 주입을 막기 위해 token_urlsafe 문자만 허용.
_KEY_RE = re.compile(r"acik_[A-Za-z0-9_-]{20,}")


def _is_loopback_host(host: str) -> bool:
    name = (host or "").strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def validate_base_url(base_url: str) -> str:
    """설치 스크립트에 안전하게 넣을 수 있는 서버 URL만 허용.

    수집기 credential이 평문으로 흐르지 않도록 loopback 외에는 HTTPS만
    허용한다(http는 로컬 개발용)."""
    base = (base_url or "").rstrip("/")
    if not _URL_RE.fullmatch(base):
        raise ValueError("base_url is not an allowed http(s) URL")
    parsed = urlsplit(base)
    if parsed.scheme != "https" and not _is_loopback_host(parsed.hostname or ""):
        raise ValueError("base_url must use https (http is allowed only for loopback)")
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


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _posix_script(base: str, asset: str, sha256: str, key: str) -> str:
    return f"""#!/bin/sh
# AgentCenter 수집기 — 더블클릭하면 서버 등록과 로그인 서비스 등록까지 끝난다.
set -eu
trap 'rm -f -- "$0"' EXIT HUP INT TERM
BASE={_sh_quote(base)}
KEY={_sh_quote(key)}
EXPECTED_SHA256={_sh_quote(sha256)}
BIN_DIR="$HOME/.agentcenter/bin"
BIN="$BIN_DIR/agentcenter-collector"
mkdir -p "$BIN_DIR"
echo "==> 수집기 다운로드 ($(uname -s) $(uname -m))"
curl -fsSL --retry 3 -o "$BIN.part" {_sh_quote(asset)}
if command -v sha256sum >/dev/null 2>&1; then
  HASH=$(sha256sum "$BIN.part" | awk '{{print $1}}')
else
  HASH=$(shasum -a 256 "$BIN.part" | awk '{{print $1}}')
fi
if [ "$HASH" != "$EXPECTED_SHA256" ]; then
  echo "수집기 체크섬이 일치하지 않습니다 — 설치를 중단합니다." >&2
  rm -f "$BIN.part"
  exit 1
fi
mv "$BIN.part" "$BIN"
chmod +x "$BIN"
xattr -d com.apple.quarantine "$BIN" 2>/dev/null || true
echo "==> 관제센터 등록"
# 조직 install key로 등록 — 이 파일에만 존재하고 성공 후 스크립트가 삭제된다.
"$BIN" enroll --url "$BASE" --token "$KEY"
echo "==> 로그인 서비스 등록"
"$BIN" install-service
echo "==> 설치 완료. 관제센터 인프라 화면에서 새 머신을 확인하세요."
"""


def _windows_script(base: str, asset: str, sha256: str, key: str) -> str:
    fallback = (
        'if errorlevel 1 "%SYS%\\WindowsPowerShell\\v1.0\\powershell.exe" '
        '-NoProfile -ExecutionPolicy Bypass -Command "'
        "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; "
        f"Invoke-WebRequest -UseBasicParsing -Uri '{asset}' -OutFile '%PART%'\"\n"
    )
    hash_line = (
        '"%SYS%\\certutil.exe" -hashfile "%PART%" SHA256 > "%TEMP%\\agentcenter-hash.txt"\n'
        "if errorlevel 1 goto fail\n"
        'set "HASH="\n'
        'for /f "skip=1 delims=" %%H in (\'type "%TEMP%\\agentcenter-hash.txt"\') do '
        'if not defined HASH set "HASH=%%H"\n'
        'if defined HASH set "HASH=%HASH: =%"\n'
    )
    body = f"""@echo off
chcp 65001 >nul
setlocal
rem AgentCenter collector - double-click to enroll and register startup.
set "BASE={base}"
set "KEY={key}"
set "SYS=%SystemRoot%\\System32"
set "DIR=%LOCALAPPDATA%\\agentcenter\\bin"
set "EXE=%DIR%\\agentcenter-collector.exe"
set "PART=%EXE%.part"
if not exist "%DIR%" mkdir "%DIR%"
echo ==^> Downloading collector
"%SYS%\\curl.exe" -fsSL --retry 3 -o "%PART%" "{asset}"
{fallback}if errorlevel 1 goto fail
{hash_line}if /I not "%HASH%"=="{sha256}" goto fail
rem Stop the running old collector before replacing its locked exe.
"%SYS%\\taskkill.exe" /F /IM agentcenter-collector.exe >nul 2>&1
move /Y "%PART%" "%EXE%" >nul
if errorlevel 1 goto fail
echo ==^> Enrolling with AgentCenter
rem Org install key enrollment - the key lives only in this file.
"%EXE%" enroll --url "%BASE%" --token "%KEY%"
if errorlevel 1 goto fail
echo ==^> Registering startup entry
"%EXE%" install-service
if errorlevel 1 goto fail
echo ==^> Install complete. Check the dashboard for this machine.
pause
rem Self-delete - the embedded install key must not linger in Downloads.
(goto) 2>nul & del /f /q "%~f0" >nul 2>&1
exit /b 0
:fail
echo Install failed - send the error above to your administrator.
pause
exit /b 1
"""
    return body.replace("\n", "\r\n")


def build_installer(
    os_name: str,
    base_url: str,
    arch: str = "",
    install_key: str = "",
) -> tuple[str, str, str]:
    """(파일명, MIME, 스크립트 본문) — 지원하지 않는 플랫폼은 ValueError.

    install_key는 `acik_` 조직 설치 키 평문 — 스크립트에 내장돼 enroll에
    사용된다. 형식이 맞지 않으면 ValueError(주입 방지)."""
    if not _KEY_RE.fullmatch(install_key):
        raise ValueError("install_key must be an acik_ install key")
    if os_name not in _OSES:
        raise ValueError("unsupported os")
    asset = asset_url(os_name, arch)
    if asset is None:
        raise ValueError("unsupported platform")
    # 해시는 핀 고정한 릴리스에만 유효하다 — 태그를 바꾸면 새 에셋의 해시가
    # 없으므로 발급을 거부한다(이전 해시로 잘못 검증하지 않는다).
    sha256 = (
        _ASSET_SHA256.get(asset.rsplit("/", 1)[-1])
        if _RELEASE == _PINNED_RELEASE
        else None
    )
    if sha256 is None:
        raise ValueError("collector asset checksum is not pinned")
    base = validate_base_url(base_url)
    if os_name == "windows":
        return (
            "install-agentcenter-collector.cmd",
            "text/plain; charset=utf-8",
            _windows_script(base, asset, sha256, install_key),
        )
    suffix = "command" if os_name == "macos" else "sh"
    return (
        f"install-agentcenter-collector.{suffix}",
        "text/x-shellscript; charset=utf-8",
        _posix_script(base, asset, sha256, install_key),
    )
