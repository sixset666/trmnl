# Удаляет автозапуск сервера TRMNL («Делюги») из папки автозагрузки Windows.
$ErrorActionPreference = "Stop"

$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "TRMNL Делюги Server.lnk"

if (Test-Path $shortcutPath) {
    Remove-Item -Force $shortcutPath
    Write-Host "[OK] Автозапуск удалён: $shortcutPath" -ForegroundColor Green
} else {
    Write-Host "[INFO] Ярлык автозапуска не найден: $shortcutPath"
}
