# Start only the isolated, local demonstration. No scheduled tasks or production settings.
[CmdletBinding()]
param([ValidateRange(1024,65535)][int] $Port = 18081, [string] $MySQLHome)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if ($Port -eq 8000) { throw 'Select a separate port, for example 18081.' }
    $labArgs = @('demo', '--port', $Port)
    if ($MySQLHome) {
        if (!(Test-Path -LiteralPath (Join-Path $MySQLHome 'bin\mysqld.exe'))) { throw 'Invalid MySQL ZIP folder.' }
        $labArgs += @('--mysql-home', (Resolve-Path -LiteralPath $MySQLHome).Path)
    } else {
        if (!(Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Use a local Docker engine or specify -MySQLHome.' }
        docker info --format '{{.ServerVersion}}' | Out-Null
        if ($LASTEXITCODE) { throw 'Start the local Docker engine first or use -MySQLHome.' }
    }
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) {
        if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv .venv }
        else { python -m venv .venv }
        if ($LASTEXITCODE -or !(Test-Path -LiteralPath $python)) { throw 'Python 3.14 or 3.15 is required.' }
    }
    $manifest = Join-Path $PSScriptRoot '.venv\workbench-requirements.sha256'
    $hashes = (Get-ChildItem -LiteralPath $PSScriptRoot -Filter 'requirements*.txt' -File | Sort-Object Name |
        Get-FileHash -Algorithm SHA256 | Select-Object -ExpandProperty Hash) -join ' '
    if (!(Test-Path -LiteralPath $manifest) -or (Get-Content -LiteralPath $manifest -Raw).Trim() -ne $hashes) {
        & $python -m pip install --disable-pip-version-check -r requirements.txt
        if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
        & $python -m pip check
        if ($LASTEXITCODE) { throw 'Dependency check failed.' }
        Set-Content -LiteralPath $manifest -Value $hashes -Encoding ASCII
    }
    & $python -B -m tools.lab @labArgs
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 130) { throw 'Demo stopped unexpectedly.' }
} finally {
    Pop-Location
}
