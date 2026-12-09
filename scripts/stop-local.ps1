$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pidPath = Join-Path $projectRoot 'data\runtime\processes.json'
if (-not (Test-Path -LiteralPath $pidPath)) { Write-Output 'No recorded local services.'; exit 0 }
$records = Get-Content -Raw -LiteralPath $pidPath | ConvertFrom-Json
foreach ($record in $records) {
    $running = Get-Process -Id $record.Id -ErrorAction SilentlyContinue
    if (-not $running) { continue }
    $details = Get-CimInstance Win32_Process -Filter "ProcessId = $($record.Id)"
    $expectedScript = switch ($record.Name) {
        'worker' { 'worker.py' }
        'collector' { 'minute_collector.py' }
        'recorder' { 'daily_recorder.py' }
        'dashboard' { 'streamlit' }
        default { throw "Unknown recorded service: $($record.Name)" }
    }
    if ($running.StartTime.ToUniversalTime().ToString('o') -ne $record.StartedUtc -or $details.CommandLine -notmatch [regex]::Escape($expectedScript)) {
        throw "Process $($record.Id) no longer matches its recorded service; refusing to stop it."
    }
    # Windows venv launchers have a Python child holding the actual server/lock.
    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($record.Id)"
    foreach ($child in $children) {
        if ($child.Name -eq 'python.exe' -and $child.CommandLine -match [regex]::Escape($expectedScript)) {
            Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue
        }
    }
    Stop-Process -Id $record.Id -ErrorAction SilentlyContinue
    Write-Output "Stopped $($record.Name) PID $($record.Id). SQLite trade history is retained."
}
