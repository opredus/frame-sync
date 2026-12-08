# Gera o executável (dist\FrameSync) e o instalador (dist\FrameSync-Setup-x.y.z.exe)
# uso:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.\.venv\Scripts\python -m pip install -q --upgrade pip
.\.venv\Scripts\python -m pip install -q -r requirements.txt pyinstaller pillow

.\.venv\Scripts\python tools\make_icon.py
.\.venv\Scripts\pyinstaller FrameSync.spec --noconfirm --clean

$iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($iscc) {
    & $iscc installer\FrameSync.iss
    Write-Host "Instalador pronto em dist\" -ForegroundColor Green
} else {
    Write-Host "Inno Setup 6 não encontrado: gerei só a pasta dist\FrameSync. Instale com: winget install JRSoftware.InnoSetup" -ForegroundColor Yellow
}
