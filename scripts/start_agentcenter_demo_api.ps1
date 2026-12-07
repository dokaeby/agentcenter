#Requires -Version 5.1
<#
.SYNOPSIS
  AgentCenter 데모 API 서버 2개 인스턴스 기동 — 로그인 자동 시작용.
.DESCRIPTION
  - 127.0.0.1:8000   Windows 로컬 UI/API
  - 172.21.32.1:8001 WSL 게이트웨이 주소 (WSL 수집기용)
  두 프로세스 모두 프로젝트 data/local-demo의 같은 데모 DB를 사용한다.
  이미 health가 200이면 해당 인스턴스는 건너뛴다(멱등). WSL 게이트웨이
  주소가 없으면 최대 60초 기다린 뒤 그래도 없으면 8001만 건너뛴다.
  로그는 프로젝트 logs/local-demo/agentcenter_api_*.log.
#>
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\python.exe'
$logDir = Join-Path $repo 'logs\local-demo'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$dataDir = Join-Path $repo 'data\local-demo'
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$env:AGENTCENTER_DB_PATH = Join-Path $dataDir 'agentcenter_demo.db'
$env:AGENTCENTER_MODE = 'debug'

function Test-Api([string]$url) {
    try {
        return (Invoke-WebRequest -Uri "$url/api/v1/health" -TimeoutSec 3 -UseBasicParsing).StatusCode -eq 200
    } catch { return $false }
}

function Start-Api([string]$bindHost, [int]$port, [string]$tag) {
    $stamp = (Get-Date).ToString('yyyyMMddTHHmmssfff')
    $out = Join-Path $logDir "agentcenter_api_${tag}_${stamp}.out.log"
    $err = Join-Path $logDir "agentcenter_api_${tag}_${stamp}.err.log"
    Start-Process -FilePath $python `
        -ArgumentList '-m', 'uvicorn', 'agentcenter.api.app:app',
            '--host', $bindHost, '--port', "$port" `
        -WorkingDirectory $repo -WindowStyle Hidden `
        -RedirectStandardOutput $out -RedirectStandardError $err
}

if (-not (Test-Api 'http://127.0.0.1:8000')) {
    Start-Api '127.0.0.1' 8000 'local'
}

# WSL 게이트웨이 주소 대기 — 로그인 직후 WSL 어댑터가 아직 없을 수 있다.
$wslHost = '172.21.32.1'
function Test-WslHost {
    if (Get-NetIPAddress -IPAddress $wslHost -ErrorAction SilentlyContinue) { return $true }
    # 제한된 실행 계정에서는 Get-NetIPAddress가 어댑터를 숨길 수 있다.
    return [bool](ipconfig | Select-String -SimpleMatch $wslHost -Quiet)
}
$deadline = (Get-Date).AddSeconds(60)
while (-not (Test-WslHost) `
        -and (Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 5
}
if ((Test-WslHost) `
        -and -not (Test-Api "http://${wslHost}:8001")) {
    Start-Api $wslHost 8001 'wsl'
}
