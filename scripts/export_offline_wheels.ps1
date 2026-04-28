Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$wheelDir = Join-Path $root "vendor\\wheels"
if (Test-Path $wheelDir) { Remove-Item -LiteralPath $wheelDir -Recurse -Force }
New-Item -ItemType Directory -Path $wheelDir -Force | Out-Null

python -m pip install --upgrade pip
python -m pip download -r requirements.txt -d $wheelDir

Write-Host "[ok] offline wheelhouse ready: $wheelDir"
