# Local Windows build script (runs unit tests + PyInstaller --onefile)
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    $Python = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
    Write-Host "==> Running unit tests..." -ForegroundColor Cyan
    & $Python -m py_compile run_desktop.py desktop/models.py desktop/parser.py desktop/sync.py desktop/sync_worker.py desktop/main.py notifier/notify.py
    & $Python -m unittest discover -s tests -v

    Write-Host "==> Building dist\TaskOrganizer.exe..." -ForegroundColor Cyan
    Get-Process TaskOrganizer -ErrorAction SilentlyContinue | Stop-Process -Force
    & $Python -m PyInstaller --clean desktop/TaskOrganizer.spec

    if (-not (Test-Path "dist\config.json") -and (Test-Path "config.json")) {
        Copy-Item "config.json" "dist\config.json"
        Write-Host "==> Copied config.json to dist\config.json" -ForegroundColor Green
    }
    Write-Host "==> Done! Executable: $Root\dist\TaskOrganizer.exe" -ForegroundColor Green
} finally {
    Pop-Location
}
