# Windows 用: アプリを作ってデスクトップに置く
#   PowerShell で:  powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = if ($env:PYTHON) { $env:PYTHON } else { "py" }
& $py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q tests
if ($LASTEXITCODE -ne 0) { throw "テストが失敗しました" }
.\.venv\Scripts\pyinstaller.exe --noconfirm cinemavibe.spec
if ($LASTEXITCODE -ne 0) { throw "ビルドに失敗しました" }

$desktop = [Environment]::GetFolderPath("Desktop")
$dest = Join-Path $desktop "CinemaVibe"
if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
Copy-Item -Recurse "dist\CinemaVibe" $dest

# デスクトップにショートカット「シネマバイブ」を作る
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut((Join-Path $desktop "シネマバイブ.lnk"))
$lnk.TargetPath = Join-Path $dest "CinemaVibe.exe"
$lnk.WorkingDirectory = $dest
$lnk.Save()
Write-Host ""
Write-Host "完了: デスクトップに「シネマバイブ」ショートカットを置きました。"
