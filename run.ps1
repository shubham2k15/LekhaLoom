$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $project

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    Write-Host 'Creating local Python environment...'
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python virtual environment creation failed. Check that Python 3.10+ is installed and available as python.' }
}

$python = Join-Path $project '.venv\Scripts\python.exe'
if (-not (Test-Path '.venv\lekhaloom-deps-installed')) {
    Write-Host 'Installing demo dependencies (first run only)...'
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the network connection and requirements.txt, then run .\run.ps1 again.' }
    New-Item -ItemType File '.venv\lekhaloom-deps-installed' | Out-Null
}

New-Item -ItemType Directory -Force (Join-Path $project 'data') | Out-Null
$outLog = Join-Path $project 'data\server.out.log'
$errLog = Join-Path $project 'data\server.err.log'
$server = Start-Process -FilePath $python -ArgumentList '-m uvicorn app:app --host 127.0.0.1 --port 8000' -WorkingDirectory $project -WindowStyle Hidden -PassThru -RedirectStandardOutput $outLog -RedirectStandardError $errLog
try {
    $ready = $false
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 500
        if ($server.HasExited) { throw "LekhaLoom server exited. See $errLog" }
        try {
            $null = Invoke-WebRequest 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 2
            $ready = $true
            break
        } catch {
            Start-Sleep -Milliseconds 250
        }
    }
    if (-not $ready) { throw "LekhaLoom did not start in time. See $errLog" }
    Start-Process 'http://127.0.0.1:8000'
    Write-Host 'LekhaLoom is ready at http://127.0.0.1:8000'
    Write-Host 'Keep this PowerShell window open. Press Enter to stop the demo.'
    $null = Read-Host
} finally {
    if (-not $server.HasExited) { Stop-Process -Id $server.Id -Force }
}
