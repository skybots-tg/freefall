# Freefall on Windows: the Python brain and the `freefall` command in .venv.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1           install
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -NoVoice  skip the microphone extra
#
# Needs Windows 10 or 11 and Python 3.11+ (python.org or `winget install Python.Python.3.13`).
# Installs pinned dependencies only, into .venv inside this folder. Nothing is
# installed system-wide and no key is asked for here. Freefall then runs from the
# terminal (`freefall run`), as an MCP server (`freefall mcp`), as a brain
# (`freefall serve`) or behind the tray app in windows-app\ (see the README).
param([switch]$NoVoice)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Find-Python {
    foreach ($cmd in @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("python"))) {
        $exe = Get-Command $cmd[0] -ErrorAction SilentlyContinue
        if (-not $exe) { continue }
        $probe = @($cmd | Select-Object -Skip 1) + @("-c", "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)")
        & $cmd[0] @probe 2>$null
        if ($LASTEXITCODE -eq 0) { return ,$cmd }
    }
    return $null
}

Write-Host "`n==> Python brain (.venv)"
$Venv = Join-Path $Root ".venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    $py = Find-Python
    if (-not $py) {
        Write-Error "Python 3.11 or newer is missing. Install it from python.org or run: winget install Python.Python.3.13"
    }
    $pyArgs = @($py | Select-Object -Skip 1) + @("-m", "venv", $Venv)
    & $py[0] @pyArgs
    if ($LASTEXITCODE -ne 0) { Write-Error "could not create .venv" }
}
$extras = if ($NoVoice) { "dev" } else { "dev,voice" }
& $VenvPy -m pip install --quiet --disable-pip-version-check -e ".[$extras]"
if ($LASTEXITCODE -ne 0) { Write-Error "pip install failed" }

Write-Host "`n==> Check"
& (Join-Path $Venv "Scripts\freefall.exe") doctor

Write-Host "`nDone. Activate it with:  .venv\Scripts\Activate.ps1"
Write-Host "Then try a safe dry run:  freefall run --provider fake:demo --decider local --text `"show me a dry run`""
