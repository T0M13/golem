# Stops Forge3D and any ComfyUI it started, freeing RAM and VRAM.
$ErrorActionPreference = "SilentlyContinue"

Write-Host "Stopping Forge3D and ComfyUI ..." -ForegroundColor Yellow

$killed = 0
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ForEach-Object {
    $cmd = $_.CommandLine
    if ($cmd -and ($cmd -like "*app.server*" -or $cmd -like "*ComfyUI*main.py*" -or $cmd -like "*persistent_worker*")) {
        Stop-Process -Id $_.ProcessId -Force
        $script:killed++
    }
}

Start-Sleep -Seconds 2
$pidFile = Join-Path $PSScriptRoot "data\comfy.pid"
if (Test-Path $pidFile) { Remove-Item $pidFile -Force }

$left = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -like "*app.server*" -or $_.CommandLine -like "*ComfyUI*main.py*" }

if ($left) {
    Write-Host "Some processes are still running:" -ForegroundColor Red
    $left | Select-Object ProcessId | Format-Table
} else {
    Write-Host "Stopped $killed process(es). Nothing left running." -ForegroundColor Green
}

$free = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB, 1)
Write-Host "$free GB RAM free."
