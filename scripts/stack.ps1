<#
.SYNOPSIS
  Windows-friendly equivalents of `make dev`, `make up`, and `make dev-down` (no GNU Make required).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stack.ps1 dev
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stack.ps1 up
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stack.ps1 dev-down
#>
[CmdletBinding()]
param(
  [Parameter(Position = 0)]
  [ValidateSet('dev', 'dev-down', 'up', 'down', 'help')]
  [string] $Action = 'help'
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$envFile = Join-Path $RepoRoot 'backend\.env'
$envExample = Join-Path $RepoRoot 'backend\.env.example'

function Ensure-BackendEnv {
  if (-not (Test-Path $envFile) -and (Test-Path $envExample)) {
    Copy-Item $envExample $envFile
    Write-Host 'Created backend\.env from .env.example (set JWT_SECRET for non-dev use)'
  }
}

function Invoke-Compose {
  param([string[]] $ComposeArgs)
  $cmd = Get-Command docker -ErrorAction SilentlyContinue
  if (-not $cmd) { throw 'Docker not found. Install Docker Desktop and retry.' }
  & docker @ComposeArgs
  if ($LASTEXITCODE -ne 0) { throw "docker $($ComposeArgs -join ' ') failed (exit $LASTEXITCODE)" }
}

$composeDev = @(
  'compose', '-f', 'docker-compose.yml', '-f', 'docker-compose.dev.yml'
)
$composeProd = @('compose')

switch ($Action) {
  'dev' {
    Ensure-BackendEnv
    try {
      Invoke-Compose ($composeDev + @('up', '-d', '--build', 'postgres', 'backend', 'worker', 'frontend'))
    } catch {
      Write-Host 'Compose dev up failed; retrying in 2s...' -ForegroundColor Yellow
      Start-Sleep -Seconds 2
      Invoke-Compose ($composeDev + @('up', '-d', '--build', 'postgres', 'backend', 'worker', 'frontend'))
    }
    Write-Host ''
    Write-Host '  Dev UI:      http://localhost:3000  (next dev)'
    Write-Host '  Backend:     http://localhost:8000  (uvicorn --reload)'
    Write-Host '  Docs:        http://localhost:8000/docs'
    Write-Host ''
    Write-Host '  When finished: scripts\stack.ps1 dev-down  then  scripts\stack.ps1 up'
    Write-Host ''
  }
  'dev-down' {
    Invoke-Compose ($composeDev + @('down'))
  }
  'up' {
    Ensure-BackendEnv
    $upOk = $false
    try {
      Invoke-Compose ($composeProd + @('up', '-d'))
      $upOk = $true
    } catch {
      Write-Host 'Compose up failed; retrying...' -ForegroundColor Yellow
      Start-Sleep -Seconds 2
      try {
        Invoke-Compose ($composeProd + @('start'))
        $upOk = $true
      } catch { }
    }
    if (-not $upOk) {
      Write-Host 'Removing stale containers (if any)...' -ForegroundColor Yellow
      @('dhara-postgres', 'dhara-backend', 'dhara-worker', 'dhara-frontend', 'dhara-app') | ForEach-Object {
        docker rm -f $_ 2>$null | Out-Null
      }
      Invoke-Compose ($composeProd + @('up', '-d'))
    }
    Write-Host ''
    Write-Host '  UI:      http://localhost:80'
    Write-Host '  Backend: http://localhost:8000'
    Write-Host ''
  }
  'down' {
    Invoke-Compose ($composeProd + @('down'))
  }
  default {
    Write-Host @'

  scripts\stack.ps1 dev        Dev: API reload + npm run dev on :3000
  scripts\stack.ps1 dev-down   Stop dev stack
  scripts\stack.ps1 up         Production-like stack on :80
  scripts\stack.ps1 down       Stop stack (keeps DB volume)

'@
  }
}