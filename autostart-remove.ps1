# Убирает автозапуск (задачу 'team-orchestrator'). Сам сервер не останавливает — для этого stop.ps1.
Unregister-ScheduledTask -TaskName 'team-orchestrator' -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Автозапуск снят. Остановить сейчас: stop.ps1 в каталоге проекта"
