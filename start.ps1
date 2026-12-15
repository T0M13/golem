# Golem launcher. Starts the web app (and the 3D engine when you first generate).
# Only one copy ever runs. Closing the browser tab stops everything.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# --- refuse to run twice ----------------------------------------------------
$already = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
             Where-Object { $_.CommandLine -like "*app.server*" })
if ($already.Count -gt 0) {
    Write-Host "Golem is already running - opening it." -ForegroundColor Yellow
    Start-Process "http://127.0.0.1:7861"
    Start-Sleep -Seconds 3
    exit 0
}

# --- find the engine that setup installed -----------------------------------
$comfy = $null
$saved = Join-Path $PSScriptRoot "comfy-path.txt"
if (Test-Path $saved) { $comfy = (Get-Content $saved -Raw).Trim() }
if (-not $comfy -or -not (Test-Path (Join-Path $comfy "main.py"))) {
    $comfy = $null
    foreach ($c in @((Join-Path $PSScriptRoot "vendor\ComfyUI"), "C:\AI\ComfyUI", (Join-Path $HOME "ComfyUI"))) {
        if (Test-Path (Join-Path $c "main.py")) { $comfy = $c; break }
    }
}
if (-not $comfy) {
    Write-Host ""
    Write-Host "  Golem is not set up yet." -ForegroundColor Red
    Write-Host "  Please run 'Setup Golem.cmd' first." -ForegroundColor Yellow
    Write-Host ""
    Read-Host "Press Enter to close"
    exit 1
}
$env:GOLEM_COMFY_PATH = $comfy

$py = Join-Path $comfy "venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $py) {
    Write-Host "Python not found. Please run 'Setup Golem.cmd' first." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}

Write-Host ""
Write-Host "  Golem is starting..." -ForegroundColor Yellow
Write-Host "  Your browser will open at http://127.0.0.1:7861" -ForegroundColor DarkGray
Write-Host "  Close the tab when done. Active queues keep running until finished." -ForegroundColor DarkGray
Write-Host ""

& $py -m app.server --open
