# Останавливает только супервизор и сервер team-orchestrator (по командной строке). Другие python-процессы не трогает.
# stop.flag не даёт супервизору/задаче поднять сервер снова до start.ps1 или до следующей загрузки Windows.
$base = $PSScriptRoot
Set-Content -Path (Join-Path $base 'data\stop.flag') -Value (Get-Date -Format o)
$pat = @("$base\app\supervisor.py", "$base\app\server.py")
$found = $false
foreach ($s in $pat) {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object { $_.CommandLine -like "*$s*" } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "Остановлен PID $($_.ProcessId) ($([IO.Path]::GetFileName($s)))"; $found = $true }
}
if (-not $found) { Write-Host 'Не запущен' }
