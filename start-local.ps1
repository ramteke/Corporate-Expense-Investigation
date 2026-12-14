$ErrorActionPreference = 'Stop'
$bridgeDirectory = Join-Path $PSScriptRoot 'chatgpt-bridge'
$electron = Join-Path $bridgeDirectory 'node_modules\electron\dist\electron.exe'

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if (-not $python) {
    throw 'Python 3.11 or later is required. Install Python, then run this script again.'
}
$pythonArgs = @()
if ($python.Name -eq 'py.exe' -or $python.Name -eq 'py') { $pythonArgs = @('-3') }
$versionText = & $python.Source @pythonArgs --version 2>&1
if ($LASTEXITCODE -ne 0 -or $versionText -notmatch 'Python 3\.(1[1-9]|[2-9][0-9])') {
    throw "Python 3.11 or later is required. Found: $versionText"
}

if (-not (Test-Path -LiteralPath $electron)) {
    throw 'ChatGPT sign-in dependencies are missing. In chatgpt-bridge, run: npm install'
}

$tokenBytes = New-Object byte[] 32
$randomGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
try { $randomGenerator.GetBytes($tokenBytes) } finally { $randomGenerator.Dispose() }
$env:CHATGPT_BRIDGE_TOKEN = [Convert]::ToBase64String($tokenBytes)
$databaseDirectory = Join-Path $PSScriptRoot 'data'
New-Item -ItemType Directory -Path $databaseDirectory -Force | Out-Null
$logDirectory = Join-Path $env:LOCALAPPDATA 'CorporateExpenseInvestigation\logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$bridgeStdout = Join-Path $logDirectory 'chatgpt-bridge.log'
$bridgeStderr = Join-Path $logDirectory 'chatgpt-bridge-error.log'
$bridge = Start-Process -FilePath $electron -ArgumentList '.' -WorkingDirectory $bridgeDirectory -WindowStyle Hidden -PassThru -RedirectStandardOutput $bridgeStdout -RedirectStandardError $bridgeStderr
try {
    Start-Sleep -Seconds 2
    if ($bridge.HasExited) {
        throw 'The ChatGPT bridge did not start. Check its logs under %LOCALAPPDATA%\CorporateExpenseInvestigation\logs.'
    }
    Write-Host 'Starting Corporate Expense Investigation at http://127.0.0.1:8080/'
    Push-Location $PSScriptRoot
    try { & $python.Source @pythonArgs -m expense_investigation }
    finally { Pop-Location }
} finally {
    if (-not $bridge.HasExited) { Stop-Process -Id $bridge.Id -Force -ErrorAction SilentlyContinue }
}
