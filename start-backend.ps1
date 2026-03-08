# start-backend.ps1
# Usage: Right-click -> Run with PowerShell, or run from PowerShell prompt in project root.

$ErrorActionPreference = 'Stop'

# Determine script directory (project root)
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $ProjectRoot

Write-Host "Starting backend from project root: $ProjectRoot"

$VenvDir = Join-Path $ProjectRoot 'venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$Requirements = Join-Path $ProjectRoot 'backend\requirements.txt'

function Convert-ToBase64Url {
    param([byte[]]$Bytes)
    $b64 = [Convert]::ToBase64String($Bytes)
    # Base64url: replace characters and remove padding
    return ($b64 -replace '\+','-' -replace '/','_' -replace '=','')
}

function Ensure-DataEncryptionKey {
    if (-not [string]::IsNullOrWhiteSpace($env:DATA_ENCRYPTION_KEY)) {
        return
    }

    $envFile = Join-Path $ProjectRoot '.env'
    if (Test-Path $envFile) {
        $existing = Get-Content -Path $envFile -ErrorAction SilentlyContinue
        foreach ($line in $existing) {
            if ($line -match '^\s*DATA_ENCRYPTION_KEY\s*=\s*(.+)\s*$') {
                $val = $Matches[1].Trim()
                if (-not [string]::IsNullOrWhiteSpace($val)) {
                    $env:DATA_ENCRYPTION_KEY = $val
                    Write-Host "Loaded DATA_ENCRYPTION_KEY from .env"
                    return
                }
            }
        }
    }

    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $generated = Convert-ToBase64Url -Bytes $bytes
    $env:DATA_ENCRYPTION_KEY = $generated

    if (-not (Test-Path $envFile)) {
        New-Item -ItemType File -Path $envFile -Force | Out-Null
    }

    $current = Get-Content -Path $envFile -ErrorAction SilentlyContinue
    $hasKeyLine = $false
    foreach ($line in $current) {
        if ($line -match '^\s*DATA_ENCRYPTION_KEY\s*=') { $hasKeyLine = $true; break }
    }
    if (-not $hasKeyLine) {
        Add-Content -Path $envFile -Value "DATA_ENCRYPTION_KEY=$generated"
        Write-Host "Generated DATA_ENCRYPTION_KEY and saved it to .env"
    } else {
        Write-Host "Generated DATA_ENCRYPTION_KEY for this session (existing .env had a key line but no value was loaded)"
    }
}

function Test-VenvHealthy {
    param([string]$PythonExe)
    if (-not (Test-Path $PythonExe)) { return $false }
    try {
        $out = & $PythonExe -c "import sys; print(sys.version); print(sys.executable)" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Get-SystemPythonForVenv {
    # Prefer the Python launcher on Windows.
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($null -ne $py) {
        return @{ Cmd = 'py'; Args = @('-3') }
    }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $python) {
        return @{ Cmd = 'python'; Args = @() }
    }
    $python3 = Get-Command python3 -ErrorAction SilentlyContinue
    if ($null -ne $python3) {
        return @{ Cmd = 'python3'; Args = @() }
    }
    throw 'No Python installation found. Install Python 3 and try again.'
}

$needsRebuild = $false
if (-not (Test-Path $VenvDir)) {
    $needsRebuild = $true
} elseif (-not (Test-VenvHealthy -PythonExe $VenvPython)) {
    $needsRebuild = $true
}

if ($needsRebuild) {
    Write-Host "Virtual environment is missing or broken (often due to copied venv). Rebuilding..."
    if (Test-Path $VenvDir) {
        Remove-Item -Recurse -Force $VenvDir
    }

    $sysPy = Get-SystemPythonForVenv
    Write-Host ("Creating venv using: " + $sysPy.Cmd + ' ' + ($sysPy.Args -join ' '))
    & $sysPy.Cmd @($sysPy.Args + @('-m', 'venv', $VenvDir))

    if (-not (Test-VenvHealthy -PythonExe $VenvPython)) {
        throw "Failed to create a working venv at $VenvDir"
    }
}

# Ensure dependencies are installed
Write-Host "Ensuring backend dependencies are installed..."
& $VenvPython -m pip install --upgrade pip
if (Test-Path $Requirements) {
    & $VenvPython -m pip install -r $Requirements
} else {
    # Fallback for repos missing requirements.txt
    & $VenvPython -m pip install fastapi "uvicorn[standard]" pymongo dnspython python-dotenv passlib python-jose email-validator
}

# Ensure backend package imports resolve from project root
$env:PYTHONPATH = $ProjectRoot

# Ensure encryption key exists (used by securekit/encryption.py)
Ensure-DataEncryptionKey

Write-Host "Launching uvicorn ($VenvPython -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000)"
& $VenvPython -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
