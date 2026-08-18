param(
    [switch]$Check
)

$ErrorActionPreference = "Stop"
$PluginRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RequirementsPath = Join-Path $PluginRoot "requirements.txt"
$ServerPath = Join-Path $PluginRoot "runtime\mcp_server.py"

function Write-Status([string]$Message) {
    [Console]::Error.WriteLine("[drone-agent-tools] $Message")
}

function Find-Python {
    if ($env:DRONE_AGENT_PYTHON) {
        if (-not (Test-Path -LiteralPath $env:DRONE_AGENT_PYTHON -PathType Leaf)) {
            throw "DRONE_AGENT_PYTHON does not point to a file."
        }
        return @{ Command = $env:DRONE_AGENT_PYTHON; Prefix = @() }
    }

    $codexRuntimes = Join-Path $HOME ".cache\codex-runtimes"
    if (Test-Path -LiteralPath $codexRuntimes -PathType Container) {
        $candidate = Get-ChildItem -LiteralPath $codexRuntimes -Filter "python.exe" -File -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -like "*\dependencies\python\python.exe" } |
            Select-Object -First 1
        if ($candidate) {
            return @{ Command = $candidate.FullName; Prefix = @() }
        }
    }

    foreach ($name in @("python3", "python")) {
        $candidate = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue |
            Where-Object { $_.Source -notlike "*\Microsoft\WindowsApps\*" } |
            Select-Object -First 1
        if ($candidate) {
            return @{ Command = $candidate.Source; Prefix = @() }
        }
    }

    $launcher = Get-Command "py" -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($launcher) {
        return @{ Command = $launcher.Source; Prefix = @("-3") }
    }

    $localPrograms = Join-Path $env:LOCALAPPDATA "Programs\Python"
    if (Test-Path -LiteralPath $localPrograms -PathType Container) {
        $candidate = Get-ChildItem -LiteralPath $localPrograms -Filter "python.exe" -File -Recurse -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($candidate) {
            return @{ Command = $candidate.FullName; Prefix = @() }
        }
    }

    throw "Python 3.10+ was not found. Install Python or set DRONE_AGENT_PYTHON to python.exe."
}

if (-not (Test-Path -LiteralPath $RequirementsPath -PathType Leaf)) {
    throw "Plugin requirements.txt is missing."
}
if (-not (Test-Path -LiteralPath $ServerPath -PathType Leaf)) {
    throw "Bundled MCP runtime is missing."
}

$Python = Find-Python
$Version = & $Python.Command @($Python.Prefix) -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ($LASTEXITCODE -ne 0) {
    throw "The discovered Python interpreter could not run."
}
$VersionParts = $Version.Trim().Split(".")
if ([int]$VersionParts[0] -lt 3 -or ([int]$VersionParts[0] -eq 3 -and [int]$VersionParts[1] -lt 10)) {
    throw "Python 3.10+ is required; found $Version."
}

if ($Check) {
    Write-Status "Package check passed with Python $Version."
    exit 0
}

if ($env:DRONE_AGENT_PLUGIN_DATA) {
    $DataRoot = $env:DRONE_AGENT_PLUGIN_DATA
} elseif ($env:LOCALAPPDATA) {
    $DataRoot = Join-Path $env:LOCALAPPDATA "DroneAgentTools"
} else {
    $DataRoot = Join-Path $HOME ".drone-agent-tools"
}

$VenvRoot = Join-Path $DataRoot "runtime-v2"
$VenvPython = Join-Path $VenvRoot "Scripts\python.exe"
$MarkerPath = Join-Path $VenvRoot ".requirements.sha256"
$InstallLog = Join-Path $DataRoot "dependency-install.log"
$LockPath = Join-Path $DataRoot "dependency-install.lock"
$StatePath = Join-Path $DataRoot "state"
New-Item -ItemType Directory -Path $DataRoot -Force | Out-Null

$Lock = $null
$Deadline = [DateTime]::UtcNow.AddSeconds(240)
while (-not $Lock) {
    try {
        $Lock = [System.IO.File]::Open($LockPath, "OpenOrCreate", "ReadWrite", "None")
    } catch [System.IO.IOException] {
        if ([DateTime]::UtcNow -ge $Deadline) {
            throw "Timed out waiting for another plugin dependency installation."
        }
        Start-Sleep -Milliseconds 500
    }
}

try {
    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        Write-Status "Creating the isolated runtime (first use only)."
        & $Python.Command @($Python.Prefix) -m venv $VenvRoot *> $InstallLog
        if ($LASTEXITCODE -ne 0) {
            throw "Could not create the Python environment. See $InstallLog"
        }
    }

    $RequirementsHash = (Get-FileHash -LiteralPath $RequirementsPath -Algorithm SHA256).Hash
    $InstalledHash = if (Test-Path -LiteralPath $MarkerPath -PathType Leaf) {
        (Get-Content -LiteralPath $MarkerPath -Raw).Trim()
    } else {
        ""
    }

    if ($InstalledHash -ne $RequirementsHash) {
        Write-Status "Installing local MCP dependencies (first use may take a few minutes)."
        & $VenvPython -m pip install --disable-pip-version-check --no-input -r $RequirementsPath *> $InstallLog
        if ($LASTEXITCODE -ne 0) {
            throw "Dependency installation failed. See $InstallLog"
        }
        Set-Content -LiteralPath $MarkerPath -Value $RequirementsHash -Encoding ascii
    }
} finally {
    if ($Lock) {
        $Lock.Dispose()
    }
}

$env:DRONE_AGENT_DATA_DIR = $StatePath
& $VenvPython $ServerPath
exit $LASTEXITCODE
