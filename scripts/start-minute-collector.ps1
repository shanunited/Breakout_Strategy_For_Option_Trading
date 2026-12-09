$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$runtimePath = Join-Path $projectRoot 'data\runtime'
New-Item -ItemType Directory -Force -Path $runtimePath | Out-Null
$pidPath = Join-Path $runtimePath 'processes.json'
$records = @()
if (Test-Path -LiteralPath $pidPath) {
    # Windows PowerShell 5 wraps ConvertFrom-Json arrays when enclosed in @(...).
    $records = Get-Content -Raw -LiteralPath $pidPath | ConvertFrom-Json
    foreach ($record in $records | Where-Object Name -eq 'collector') {
        $existing = Get-Process -Id $record.Id -ErrorAction SilentlyContinue
        if ($existing -and $existing.StartTime.ToUniversalTime().ToString('o') -eq $record.StartedUtc) {
            Write-Output "Minute collector already running (PID $($record.Id))."
            exit 0
        }
    }
}
$records = @($records | Where-Object Name -ne 'collector')
$process = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','minute_collector.py') -RedirectStandardOutput (Join-Path $runtimePath 'collector.out.log') -RedirectStandardError (Join-Path $runtimePath 'collector.err.log')
$records += [pscustomobject]@{Name='collector';Id=$process.Id;StartedUtc=$process.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath}
$records | ConvertTo-Json | Set-Content -LiteralPath $pidPath -Encoding utf8
Write-Output "Started real-data minute collector PID $($process.Id). Existing paper worker continues running."
