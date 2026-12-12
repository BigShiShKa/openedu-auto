param([switch]$Shortcut)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $python -X utf8 -m PyInstaller --windowed --onedir --name OpenEduAuto --specpath build --workpath build --distpath dist --add-data "$PSScriptRoot\src\desktop\index.html;src\desktop" --collect-all webview --hidden-import win32crypt --log-level WARN desktop.py
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
if ($Shortcut) {
    & $python -X utf8 tools/desktop_shortcut.py
    if ($LASTEXITCODE -ne 0) { throw 'Shortcut creation failed' }
}
