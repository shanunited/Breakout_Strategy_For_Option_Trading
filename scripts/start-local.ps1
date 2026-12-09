param(
    [ValidateSet('live')][string]$Mode = 'live',
    [int]$Port = 8502
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Create .venv and install requirements first.' }
$runtimePath = Join-Path $projectRoot 'data\runtime'
New-Item -ItemType Directory -Force -Path $runtimePath | Out-Null
$pidPath = Join-Path $runtimePath 'processes.json'
$existingRecorder = $null
if (Test-Path -LiteralPath $pidPath) {
    $priorProcesses = Get-Content -Raw -LiteralPath $pidPath | ConvertFrom-Json
    foreach ($record in $priorProcesses) {
        $existing = Get-Process -Id $record.Id -ErrorAction SilentlyContinue
        if ($existing -and $existing.StartTime.ToUniversalTime().ToString('o') -eq $record.StartedUtc) {
            if ($record.Name -eq 'recorder') {
                $details = Get-CimInstance Win32_Process -Filter "ProcessId = $($record.Id)"
                if ($details.CommandLine -match 'daily_recorder.py') {
                    $existingRecorder = $record
                    continue
                }
            }
            throw 'Recorded services are running. Use scripts/stop-local.ps1 before restarting.'
        }
    }
}
if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) {
    throw "Port $Port already has a listener. Choose another port or stop that service."
}
$workerProcess = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','worker.py','--mode',$Mode) -RedirectStandardOutput (Join-Path $runtimePath 'worker.out.log') -RedirectStandardError (Join-Path $runtimePath 'worker.err.log')
$records = @([pscustomobject]@{Name='worker';Id=$workerProcess.Id;StartedUtc=$workerProcess.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath})
try {
    if ($Mode -eq 'live') {
        $collectorProcess = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','minute_collector.py') -RedirectStandardOutput (Join-Path $runtimePath 'collector.out.log') -RedirectStandardError (Join-Path $runtimePath 'collector.err.log')
        $records += [pscustomobject]@{Name='collector';Id=$collectorProcess.Id;StartedUtc=$collectorProcess.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath}
        if ($existingRecorder) {
            $records += $existingRecorder
        } else {
            $recorderProcess = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','daily_recorder.py') -RedirectStandardOutput (Join-Path $runtimePath 'recorder.out.log') -RedirectStandardError (Join-Path $runtimePath 'recorder.err.log')
            $records += [pscustomobject]@{Name='recorder';Id=$recorderProcess.Id;StartedUtc=$recorderProcess.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath}
        }
    }
    $dashboardProcess = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','-m','streamlit','run','app.py','--server.address','127.0.0.1','--server.port',"$Port",'--server.headless','true','--browser.gatherUsageStats','false') -RedirectStandardOutput (Join-Path $runtimePath 'dashboard.out.log') -RedirectStandardError (Join-Path $runtimePath 'dashboard.err.log')
    $records += [pscustomobject]@{Name='dashboard';Id=$dashboardProcess.Id;StartedUtc=$dashboardProcess.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath}
} finally {
    $records | ConvertTo-Json | Set-Content -LiteralPath $pidPath -Encoding utf8
}
Write-Output "Started $Mode paper worker PID $($workerProcess.Id)."
Write-Output "Dashboard: http://127.0.0.1:$Port (PID $($dashboardProcess.Id))."
Write-Output "Logs and process records: $runtimePath"
