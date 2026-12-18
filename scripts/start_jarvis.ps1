param(
    [switch]$DebugWake
)

$Root = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $Root ".venv\Scripts\python.exe"
$HudExe = Join-Path $Root "hud\src-tauri\target\release\jarvis-hud.exe"

if (-not (Test-Path $HudExe)) {
    Write-Host "Building Jarvis HUD executable first..." -ForegroundColor Cyan
    Push-Location (Join-Path $Root "hud")
    npm run tauri build -- --no-bundle
    Pop-Location
}

Write-Host "Launching Jarvis Floating HUD..." -ForegroundColor Cyan
$hudProc = Start-Process -FilePath $HudExe -PassThru

$daemonArgs = @((Join-Path $Root "backend\main.py"), "--daemon")
if ($DebugWake) {
    $daemonArgs += "--debug-wake"
}

try {
    & $PythonExe @daemonArgs
} finally {
    if ($hudProc -and -not $hudProc.HasExited) {
        Stop-Process -Id $hudProc.Id -Force -ErrorAction SilentlyContinue
    }
}
