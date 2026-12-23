param(
    [switch]$DebugWake
)

$Root = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $Root ".venv\Scripts\python.exe"
$HudExe = Join-Path $Root "hud\src-tauri\target\release\jarvis-hud.exe"

# Rebuild when the HUD program is missing or older than its source files.
$HudDir = Join-Path $Root "hud"
$HudSources = @("src", "index.html", "package.json", "src-tauri\src", "src-tauri\capabilities", "src-tauri\tauri.conf.json", "src-tauri\Cargo.toml") |
    ForEach-Object { Get-ChildItem -Path (Join-Path $HudDir $_) -Recurse -File }
$NewestSource = ($HudSources | Measure-Object -Property LastWriteTime -Maximum).Maximum

if (-not (Test-Path $HudExe) -or (Get-Item $HudExe).LastWriteTime -lt $NewestSource) {
    Write-Host "Building the Jarvis HUD (this can take a few minutes)..." -ForegroundColor Cyan
    Push-Location $HudDir
    try {
        npm run tauri build -- --no-bundle
        $BuildExitCode = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($BuildExitCode -ne 0) {
        Write-Host "HUD build failed. Close any running Jarvis HUD and try again." -ForegroundColor Red
        exit 1
    }
    # Cargo keeps the old date when nothing changed, which would trigger a rebuild every time.
    (Get-Item $HudExe).LastWriteTime = Get-Date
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
