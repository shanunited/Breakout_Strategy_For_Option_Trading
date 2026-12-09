$ErrorActionPreference = 'Stop'
$launcherPath = (Resolve-Path (Join-Path $PSScriptRoot 'start-daily-recorder.ps1')).Path
$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcherPath`""
$triggers = @((New-ScheduledTaskTrigger -AtLogOn -User $currentUser), (New-ScheduledTaskTrigger -Daily -At '15:45'))
$principal = New-ScheduledTaskPrincipal -UserId $currentUser -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName 'UpstoxV3DailyRecorder' -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Description 'Ensure the read-only V3 historical recorder is running at login and daily at 15:45 local time.' -Force | Out-Null
& $launcherPath
Write-Output 'Daily historical recorder will start automatically at Windows login.'
