$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$runtimePath = Join-Path $projectRoot 'data\runtime'
New-Item -ItemType Directory -Force -Path $runtimePath | Out-Null
$pidPath = Join-Path $runtimePath 'processes.json'
$records = @()
if (Test-Path -LiteralPath $pidPath) {
    $saved = Get-Content -Raw -LiteralPath $pidPath | ConvertFrom-Json
    foreach ($record in $saved) {
        if ($record.Name -ne 'recorder') { $records += $record; continue }
        $running = Get-Process -Id $record.Id -ErrorAction SilentlyContinue
        $details = Get-CimInstance Win32_Process -Filter "ProcessId = $($record.Id)"
        if ($running -and $running.StartTime.ToUniversalTime().ToString('o') -eq $record.StartedUtc -and $details.CommandLine -match 'daily_recorder.py') {
            Write-Output "Daily recorder already running (PID $($record.Id))."
            exit 0
        }
    }
}
$process = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','daily_recorder.py') -RedirectStandardOutput (Join-Path $runtimePath 'recorder.out.log') -RedirectStandardError (Join-Path $runtimePath 'recorder.err.log')
$records += [pscustomobject]@{Name='recorder';Id=$process.Id;StartedUtc=$process.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath}
$records | ConvertTo-Json | Set-Content -LiteralPath $pidPath -Encoding utf8
Write-Output "Started daily recorder PID $($process.Id)."
