# Starts the FastAPI server + ngrok with a FIXED public webhook URL.
#
# One-time setup (required for a stable URL on ngrok free):
#   1. Open https://dashboard.ngrok.com/domains
#   2. Click "New Domain" / claim your free static domain
#   3. Set $NgrokDomain below to that exact domain (no https://)
#   4. Set the same URL once in Meta: https://<domain>/webhook
#
# Usage (from project folder):
#   .\start-webhook.ps1

param(
    # Must match a domain reserved in your ngrok account
    [string]$NgrokDomain = "skyward-moocher-negligent.ngrok-free.dev",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
$Uvicorn = Join-Path $ProjectRoot "venv\Scripts\uvicorn.exe"
$WebhookUrl = "https://$NgrokDomain/webhook"

function Get-PortListenerPids {
    param([int]$ListenPort)
    @(Get-NetTCPConnection -LocalPort $ListenPort -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)
}

function Test-ServerListening {
    param([int]$ListenPort)
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:$ListenPort/" -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

if (-not (Test-Path $Uvicorn)) {
    Write-Error "uvicorn not found at $Uvicorn. Activate venv and install dependencies first."
}

if (-not (Get-Command ngrok -ErrorAction SilentlyContinue)) {
    Write-Error "ngrok not found on PATH. Install from https://ngrok.com/download"
}

Write-Host ""
Write-Host "=== WhatsApp webhook tunnel ===" -ForegroundColor Cyan
Write-Host "Dashboard (open in browser): http://localhost:$Port/" -ForegroundColor Green
Write-Host "Do NOT use http://0.0.0.0:$Port/ in a browser (invalid address)." -ForegroundColor Yellow
Write-Host "Fixed callback URL : $WebhookUrl"
Write-Host "Verify token       : my_secure_verify_token_123"
Write-Host "API health check   : http://localhost:$Port/api/health"
Write-Host "ngrok inspector    : http://127.0.0.1:4040"
Write-Host ""

$env:PUBLIC_WEBHOOK_URL = $WebhookUrl

$listenerPids = Get-PortListenerPids -ListenPort $Port
if ($listenerPids.Count -gt 2) {
    Write-Host "Warning: multiple processes on port $Port (PIDs: $($listenerPids -join ', '))." -ForegroundColor Yellow
    Write-Host "Stop extra uvicorn windows, then run this script again." -ForegroundColor Yellow
    Write-Host ""
}

if (-not (Test-ServerListening -ListenPort $Port)) {
    Write-Host "Starting uvicorn on port $Port in a new window..." -ForegroundColor Yellow
    $uvicornCmd = @(
        "cd '$ProjectRoot'"
        "`$env:PUBLIC_WEBHOOK_URL='$WebhookUrl'"
        "& '$Uvicorn' main:app --host 0.0.0.0 --port $Port --reload"
    ) -join "; "

    Start-Process powershell -ArgumentList @("-NoExit", "-Command", $uvicornCmd) | Out-Null

    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 1
        if (Test-ServerListening -ListenPort $Port) {
            Write-Host "uvicorn is up." -ForegroundColor Green
            break
        }
    }

    if (-not (Test-ServerListening -ListenPort $Port)) {
        Write-Error "uvicorn did not start on port $Port within 15 seconds."
    }
} else {
    Write-Host "uvicorn already listening on port $Port." -ForegroundColor Green
}

Write-Host ""
Write-Host "Starting ngrok with reserved domain: $NgrokDomain" -ForegroundColor Cyan
Write-Host "Press Ctrl+C to stop ngrok (uvicorn window stays open)." -ForegroundColor DarkGray
Write-Host ""

ngrok http $Port --domain=$NgrokDomain
