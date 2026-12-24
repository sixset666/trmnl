# Устанавливает тихий автозапуск сервера TRMNL («Делюги») при входе в Windows.
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$runScript = Join-Path $repoRoot "run.py"
$iconPath = Join-Path $repoRoot "app\src-tauri\icons\icon.ico"

if (-not (Test-Path $runScript)) {
    throw "Не найден файл сервера: $runScript"
}

$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) {
    throw "Python не найден в PATH."
}
$pyDir = Split-Path -Parent $pyCmd.Source
$pythonw = Join-Path $pyDir "pythonw.exe"
if (-not (Test-Path $pythonw)) {
    $pythonw = $pyCmd.Source
}

$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "TRMNL Делюги Server.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = "`"$runScript`""
$shortcut.WorkingDirectory = $repoRoot
$shortcut.WindowStyle = 7  # свернуто / без окна
$shortcut.Description = "Тихий фоновый запуск сервера TRMNL 7.5 E-Ink и Делюги"
if (Test-Path $iconPath) {
    $shortcut.IconLocation = "$iconPath,0"
}
$shortcut.Save()

Write-Host "[OK] Автозапуск установлен:" -ForegroundColor Green
Write-Host "     Ярлык: $shortcutPath"
Write-Host "     Запуск: $pythonw `"$runScript`""
Write-Host "     Лог при фоновом старте: $(Join-Path $repoRoot 'data\server.log')"
