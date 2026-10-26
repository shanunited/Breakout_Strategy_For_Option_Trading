param(
    [ValidateSet('demo','live')][string]$Mode = 'live',
    [int]$Port = 8501
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Create .venv and install requirements first.' }
$runtimePath = Join-Path $projectRoot 'data\runtime'
New-Item -ItemType Directory -Force -Path $runtimePath | Out-Null
$pidPath = Join-Path $runtimePath 'processes.json'
if (Test-Path -LiteralPath $pidPath) {
    $priorProcesses = Get-Content -Raw -LiteralPath $pidPath | ConvertFrom-Json
    foreach ($record in $priorProcesses) {
        $existing = Get-Process -Id $record.Id -ErrorAction SilentlyContinue
        if ($existing -and $existing.StartTime.ToUniversalTime().ToString('o') -eq $record.StartedUtc) {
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
    $dashboardProcess = Start-Process -FilePath $pythonPath -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -ArgumentList @('-u','-m','streamlit','run','app.py','--server.address','127.0.0.1','--server.port',"$Port",'--server.headless','true','--browser.gatherUsageStats','false') -RedirectStandardOutput (Join-Path $runtimePath 'dashboard.out.log') -RedirectStandardError (Join-Path $runtimePath 'dashboard.err.log')
    $records += [pscustomobject]@{Name='dashboard';Id=$dashboardProcess.Id;StartedUtc=$dashboardProcess.StartTime.ToUniversalTime().ToString('o');Executable=$pythonPath}
} finally {
    $records | ConvertTo-Json | Set-Content -LiteralPath $pidPath -Encoding utf8
}
Write-Output "Started $Mode paper worker PID $($workerProcess.Id)."
Write-Output "Dashboard: http://127.0.0.1:$Port (PID $($dashboardProcess.Id))."
Write-Output "Logs and process records: $runtimePath"
