# Usage:
#   .\run_tests.ps1              - the whole suite (skips @pytest.mark.live), in parallel. Use this before a
#                                  deploy / commit of a finished change (about 1 minute, was 3-5 serial).
#   .\run_tests.ps1 -Changed     - only the tests relevant to what you changed (uncommitted + untracked files,
#                                  see tests/changed_tests.py) plus the always-on source-scanning guard tests.
#                                  Use this while iterating on a change (typically 5-20 s).
#   .\run_tests.ps1 -Changed -Since origin/main   - same, but relative to a git ref (e.g. after committing).
#   .\run_tests.ps1 -Serial      - no parallelism (debugging order-dependent failures / readable output).
#   .\run_tests.ps1 -Workers 8   - cap the number of parallel workers (default 12).
#   .\run_tests.ps1 -Full        - all tests including live Discord smoke tests
#   .\run_tests.ps1 -k my_test   - pass extra pytest filters (still skips live)
#   .\run_tests.ps1 -Full -k foo - full run with additional filter
param(
    [switch]$Full,
    [switch]$Changed,
    [string]$Since = "HEAD",
    [switch]$Serial,
    [int]$Workers = 12,
    [Parameter(ValueFromRemainingArguments)]
    [string[]]$ExtraArgs
)

$markFilter = if ($Full) { @() } else { @("-m", "not live") }

## Use script-local paths so absolute paths are not committed to the repo
$pythonExe = Join-Path $PSScriptRoot 'venv\Scripts\python.exe'
if (-not (Test-Path $pythonExe)) { $pythonExe = 'python' }
$testsDir = Join-Path $PSScriptRoot 'tests'
Set-Location $PSScriptRoot

## Parallel workers (pytest-xdist) when installed; the suite is isolated enough to run on many processes.
$parallel = @()
if (-not $Serial) {
    & $pythonExe -c "import xdist" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $n = [Math]::Max(1, [Math]::Min($Workers, [Environment]::ProcessorCount))
        $parallel = @("-n", "$n", "--dist", "worksteal")
    } else {
        Write-Host "pytest-xdist not installed - running serially (pip install -r requirements-dev.txt)"
    }
}

## Target: the whole tests dir, or only the files relevant to the current changes.
$target = @($testsDir)
if ($Changed) {
    $picked = & $pythonExe (Join-Path $testsDir 'changed_tests.py') --since $Since --explain
    if ($LASTEXITCODE -ne 0) {
        Write-Host "could not work out the changed tests - running the whole suite"
    } elseif ($picked -and $picked.Trim() -ne 'ALL') {
        $target = @($picked.Trim() -split ' ')
        Write-Host ("running {0} relevant test file(s); run .\run_tests.ps1 (no -Changed) before deploying" -f $target.Count)
    } else {
        Write-Host "running the whole suite"
    }
}

& $pythonExe -m pytest @target -x -q --tb=short `
    @markFilter `
    @parallel `
    @ExtraArgs
