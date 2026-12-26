# Create a Start Menu shortcut for MediaIndex for the current user.
# Usage (from the repository root):
#   powershell -ExecutionPolicy Bypass -File scripts\install_start_menu.ps1
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$app = Join-Path $root 'app.py'
$icon = Join-Path $root 'assets\mediaindex.ico'

if (-not (Test-Path -LiteralPath $pythonw)) {
    throw "Virtual environment not found at $pythonw. Create .venv and install requirements first (see README)."
}
if (-not (Test-Path -LiteralPath $app)) {
    throw "app.py not found at $app"
}

$programs = [Environment]::GetFolderPath('Programs')
$shortcutPath = Join-Path $programs 'MediaIndex.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '"' + $app + '" --open'
$shortcut.WorkingDirectory = $root
$shortcut.Description = 'MediaIndex - local visual asset index'
$shortcut.WindowStyle = 7
if (Test-Path -LiteralPath $icon) {
    $shortcut.IconLocation = $icon + ',0'
}
$shortcut.Save()
Write-Host "Start Menu shortcut created: $shortcutPath"
Write-Host "Search 'MediaIndex' in Start. Right-click it and choose 'Pin to Start' to pin it."
