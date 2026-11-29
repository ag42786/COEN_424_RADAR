# Build the Lambda deployment zip.
#
# Two things this exists to get right:
#  - Linux wheels. cryptography ships compiled, platform-specific binaries, so
#    a zip built from Windows site-packages fails to import on Lambda.
#  - Never shipping .env. The keys live in Parameter Store; bundling .env would
#    put them back in the artifact and defeat the point.

# Must match the runtime selected on the Lambda function. Wheels are tagged by
# interpreter version (cp313 etc), so a mismatch here fails at import time in
# Lambda with a confusing "no module named ..." rather than anything obvious.
param([string]$PythonVersion = "3.13")

$ErrorActionPreference = "Stop"

$root  = $PSScriptRoot
$build = Join-Path $root "build"
$zip   = Join-Path $root "lambda-deploy.zip"

Write-Host "Cleaning previous build..."
if (Test-Path $build) { Remove-Item $build -Recurse -Force }
if (Test-Path $zip)   { Remove-Item $zip -Force }
New-Item -ItemType Directory -Path $build | Out-Null

Write-Host "Installing dependencies as Linux x86_64 wheels for Python $PythonVersion..."
python -m pip install `
    -r (Join-Path $root "requirements-lambda.txt") `
    --target $build `
    --platform manylinux2014_x86_64 `
    --python-version $PythonVersion `
    --only-binary=:all: `
    --quiet
if (-not $?) { throw "pip install failed" }

Write-Host "Copying source..."
foreach ($file in @("lambda_function.py", "agent.py", "baseline.py", "report.py", "storage.py", "secrets_loader.py")) {
    Copy-Item (Join-Path $root $file) -Destination $build
}
Copy-Item (Join-Path $root "tools") -Destination $build -Recurse

Write-Host "Stripping caches..."
Get-ChildItem $build -Recurse -Directory -Filter "__pycache__" |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Belt and braces: .env is never copied above, but fail loudly if it ever is.
if (Test-Path (Join-Path $build ".env")) { throw ".env ended up in the build - aborting" }

Write-Host "Zipping..."
Compress-Archive -Path (Join-Path $build "*") -DestinationPath $zip -Force

$sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Built $zip ($sizeMb MB)"
if ($sizeMb -gt 50) {
    Write-Host "WARNING: over 50 MB - too large for direct console upload; upload via S3 instead." -ForegroundColor Yellow
}
