# Запуск дашборда/orchd в фоне без окна через супервизор (перезапускает сервер при падении).
# Если зарегистрирована задача автозапуска 'team-orchestrator' — запускает её, иначе процесс через WMI (не зависит от окна/SSH).
$ErrorActionPreference = 'Stop'
$base = $PSScriptRoot
$pyw = Join-Path $base '.venv\Scripts\pythonw.exe'
$sup = Join-Path $base 'app\supervisor.py'
Remove-Item (Join-Path $base 'data\stop.flag') -ErrorAction SilentlyContinue
$running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object { $_.CommandLine -like "*$sup*" }
if ($running) { Write-Host "Супервизор уже запущен: PID $($running.ProcessId -join ', ')"; exit 0 }
$task = Get-ScheduledTask -TaskName 'team-orchestrator' -ErrorAction SilentlyContinue
if ($task) {
    Start-ScheduledTask -TaskName 'team-orchestrator'
    Write-Host "Запущена задача 'team-orchestrator'. Логи: $base\logs\supervisor.log, server.log"
} else {
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = "`"$pyw`" `"$sup`""; CurrentDirectory = $base }
    if ($r.ReturnValue -ne 0) { throw "Win32_Process.Create вернул $($r.ReturnValue)" }
    Write-Host "Запущен супервизор PID $($r.ProcessId). Логи: $base\logs\supervisor.log, server.log"
}
