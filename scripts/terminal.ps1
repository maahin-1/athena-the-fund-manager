# Build what is out of date and start the Athena terminal on http://127.0.0.1:8700 (Ctrl+C stops it).
#   scripts\terminal.ps1                 real feed (needs the Angel One settings in the settings file)
#   scripts\terminal.ps1 -Fake           deterministic fake prices, no broker
#   scripts\terminal.ps1 -Port 8701
# The page opens only from a launch link: once the terminal has the port it opens a single-use one in your browser, and prints one that works while this run lasts. Both are new each run; a
# bookmark of the bare address stops working after a restart of the terminal or of the browser.
# A failed npm or cargo step stops the script with that step's name and exit code; the browser and the terminal are not started, and a build left over from an earlier run is not launched in its place.
param([switch]$Fake, [int]$Port = 8700)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# In Windows PowerShell a native command that fails does not raise an error, whatever $ErrorActionPreference says: it only sets $LASTEXITCODE. Every npm and cargo call goes through
# here so a nonzero exit code stops the script.
function Invoke-Native {
    param([Parameter(Mandatory)][string]$What, [Parameter(Mandatory)][scriptblock]$Command)
    $global:LASTEXITCODE = 0
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE); the terminal was not started." }
}

# A page key already in this shell (from a run by hand) must not reach npm and the package scripts it runs, cargo, or the terminal, which then makes its own. The shell gets it back when the
# script ends, however it ends.
$shellKey = $env:ATHENA_OPEN_KEY
$env:ATHENA_OPEN_KEY = $null
try {
    $web = Join-Path $root 'terminal\web'
    $dist = Join-Path $web 'dist\index.html'
    # What the web build reads: the sources and page, and the package, lock and tool configuration files (a changed dependency or compiler setting changes the build too).
    $inputs = @(Get-ChildItem (Join-Path $web 'src') -Recurse -File)
    foreach ($name in 'index.html', 'package.json', 'package-lock.json', 'vite.config.ts', 'tsconfig.json') {
        $file = Join-Path $web $name
        if (Test-Path $file) { $inputs += Get-Item $file }
    }
    $newestInput = $inputs | Sort-Object LastWriteTime -Descending | Select-Object -First 1

    $modules = Join-Path $web 'node_modules'
    if (-not (Test-Path $modules)) {
        Push-Location $web
        try { Invoke-Native 'npm install' { npm install } } finally { Pop-Location }
    }
    if (-not (Test-Path $dist) -or ($newestInput -and (Get-Item $dist).LastWriteTime -lt $newestInput.LastWriteTime)) {
        Push-Location $web
        try { Invoke-Native 'npm run build' { npm run build } } finally { Pop-Location }
        if (-not (Test-Path $dist)) { throw "npm run build reported success but $dist was not written; the terminal was not started." }
    }

    # Always run cargo: it does nothing when the binary is current, and its exit code is what says the binary on disk matches the source.
    Invoke-Native 'cargo build' { cargo build --release --manifest-path (Join-Path $root 'terminal\Cargo.toml') }
    $exe = Join-Path $root 'terminal\target\release\athena-terminal.exe'
    if (-not (Test-Path $exe)) { throw "cargo build reported success but $exe was not written; the terminal was not started." }

    $arguments = @('--port', $Port, '--web-dir', $web + '\dist', '--open')  # --open: the terminal opens the page itself, once it has the port
    if ($Fake) { $arguments += '--fake-feed' }
    & $exe @arguments
}
finally { $env:ATHENA_OPEN_KEY = $shellKey }
