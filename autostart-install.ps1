# Автозапуск при входе пользователя: задача планировщика 'team-orchestrator' (уровень пользователя, без админа),
# pythonw без окна, супервизор с перезапуском сервера; повторный запуск задачи игнорируется (IgnoreNew + lock-файл).
$ErrorActionPreference = 'Stop'
$base = $PSScriptRoot
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute (Join-Path $base '.venv\Scripts\pythonw.exe') -Argument "`"$base\app\supervisor.py`"" -WorkingDirectory $base
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = 'PT30S'
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'team-orchestrator' -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description 'team-orchestrator: дашборд расхода + orchd. Отключить: autostart-remove.ps1' -Force | Out-Null
Write-Host "Задача 'team-orchestrator' зарегистрирована для $user (вход в систему, задержка 30 с)."
