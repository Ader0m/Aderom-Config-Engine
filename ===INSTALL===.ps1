# Runs the numbered install scripts in the install folder in order (1, 2, 3).
param(
    [string]$ProjectRoot = '',
    [string]$InstallDir = '',
    [switch]$ForceVenv
)

$ErrorActionPreference = 'Stop'

function Write-Info {
    param([string]$Message)
    Write-Host $Message -ForegroundColor White
}

function Write-Success {
    param([string]$Message)
    Write-Host $Message -ForegroundColor Green
}

function Write-Warn {
    param([string]$Message)
    Write-Host $Message -ForegroundColor Yellow
}

function Get-NumberedScript {
    param(
        [string]$Dir,
        [string]$Number
    )

    # Matches names ending with the given number, but not with another digit before it.
    # Example: script ending with 1.ps1, but not 21.ps1.
    $pattern = '(?<!\d)' + $Number + '$'

    $found = @(
        Get-ChildItem -LiteralPath $Dir -File -Filter '*.ps1' |
            Where-Object { $_.BaseName -match $pattern } |
            Sort-Object FullName
    )

    if ($found.Count -eq 0) {
        throw "No script ending with '$Number.ps1' found in: $Dir"
    }

    if ($found.Count -gt 1) {
        $names = ($found | ForEach-Object { $_.Name }) -join ', '
        throw "Multiple scripts ending with '$Number.ps1' found in: $Dir. Files: $names"
    }

    return $found[0].FullName
}

function Test-Mo2Running {
    # Install modifies ModOrganizer.ini and gamedata, so it must not run
    # while Mod Organizer 2 keeps those files open.
    $processes = @(Get-Process -Name 'ModOrganizer' -ErrorAction SilentlyContinue)

    return ($processes.Count -gt 0)
}

try {
    if (-not $ProjectRoot) {
        if ($PSScriptRoot) {
            $ProjectRoot = $PSScriptRoot
        }
        else {
            $ProjectRoot = (Get-Location).Path
        }
    }

    if (-not $InstallDir) {
        $InstallDir = Join-Path $ProjectRoot 'install'
    }

    if (-not (Test-Path -LiteralPath $InstallDir -PathType Container)) {
        throw "Install folder not found: $InstallDir"
    }

    $ps1Files = @(Get-ChildItem -LiteralPath $InstallDir -File -Filter '*.ps1')

    if ($ps1Files.Count -eq 0) {
        $psFiles = @(Get-ChildItem -LiteralPath $InstallDir -File -Filter '*.ps')

        if ($psFiles.Count -gt 0) {
            throw "Found .ps files in: $InstallDir. Rename them to .ps1 and run again."
        }

        throw "No .ps1 scripts found in: $InstallDir"
    }

    # Prefer Windows PowerShell 5.1 for compatibility.
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

    if (-not (Test-Path -LiteralPath $psExe -PathType Leaf)) {
        $psExe = Join-Path $PSHOME 'powershell.exe'
    }

    if (-not (Test-Path -LiteralPath $psExe -PathType Leaf)) {
        $psExe = [System.Diagnostics.Process]::GetCurrentProcess().Path
    }

    $scripts = @(
        Get-NumberedScript -Dir $InstallDir -Number '1'
        Get-NumberedScript -Dir $InstallDir -Number '2'
        Get-NumberedScript -Dir $InstallDir -Number '3'
        Get-NumberedScript -Dir $InstallDir -Number '4'
    )

    Write-Info "Project root: $ProjectRoot"
    Write-Info 'Scripts to run:'

    foreach ($script in $scripts) {
        Write-Info "  $script"
    }

    if (Test-Mo2Running) {
        throw 'Mod Organizer 2 is running. Close it before installing ACE.'
    }

    Push-Location $ProjectRoot

    try {
        foreach ($script in $scripts) {
            Write-Info "Running: $script"

            # Only step 2 accepts this switch.
            $scriptArgs = @()

            if ($script -eq $scripts[1]) {
                if ($ForceVenv) {
                    $scriptArgs += '-ForceVenv'
                }
            }

            & $psExe -NoProfile -ExecutionPolicy Bypass -File $script @scriptArgs
            $exitCode = $LASTEXITCODE

            if ($exitCode -ne 0) {
                throw "Script failed with exit code $exitCode : $script"
            }

            Write-Success "Completed: $script"
        }
    }
    finally {
        Pop-Location
    }

    Write-Success 'All install scripts completed successfully.'
    exit 0
}
catch {
    $msg = $_.Exception.Message

    if (-not $msg) {
        $msg = [string]$_
    }

    Write-Host $msg -ForegroundColor Red
    exit 1
}
