# Build (and optionally deploy) a Lambda deployment zip for one version.
#
#   .\build_lambda.ps1                       # build v2  -> lambda-v2.zip
#   .\build_lambda.ps1 -Target v1            # build v1  -> lambda-v1.zip
#   .\build_lambda.ps1 -Target v1 -Deploy    # build, then push to coen424-triage-v1-agent
#
# Layout: v1/ and v2/ each hold that version's lambda_function.py (plus any
# modules private to it). Shared code at the repo root (storage.py, tools/ ...)
# is copied in per the $targets table below. Everything lands flat at the zip
# root, so `import storage` and `lambda_function.lambda_handler` work in Lambda.
#
# Two things this exists to get right:
#  - Linux wheels. cryptography ships compiled, platform-specific binaries, so
#    a zip built from Windows site-packages fails to import on Lambda.
#  - Never shipping .env. The keys live in Parameter Store; bundling .env would
#    put them back in the artifact and defeat the point.

param(
    [ValidateSet("v1", "v2")][string]$Target = "v2",
    # Must match the runtime selected on the Lambda function. Wheels are tagged by
    # interpreter version (cp313 etc), so a mismatch here fails at import time in
    # Lambda with a confusing "no module named ..." rather than anything obvious.
    [string]$PythonVersion = "3.13",
    # Push the built zip to the function. Off by default so a build never
    # changes anything live.
    [switch]$Deploy,
    [string]$FunctionName = "",
    [string]$ProfileName = "coen424-deploy",
    [string]$Region = "us-east-1"
)

$ErrorActionPreference = "Stop"

# Per-version build recipe. v1 runs baseline.py, which uses report.py and the
# lookups in tools/, so its package carries those too.
$targets = @{
    v2 = @{
        Function     = "coen424-triage-v2-agent"
        Requirements = "requirements-lambda.txt"
        SharedFiles  = @("agent.py", "report.py", "storage.py", "secrets_loader.py", "metrics.py")
        SharedDirs   = @("tools")
    }
    v1 = @{
        Function     = "coen424-triage-v1-agent"
        Requirements = "v1/requirements.txt"
        SharedFiles  = @("baseline.py", "report.py", "storage.py", "secrets_loader.py", "metrics.py")
        SharedDirs   = @("tools")
    }
}
$cfg = $targets[$Target]
if (-not $FunctionName) { $FunctionName = $cfg.Function }

$root   = $PSScriptRoot
$src    = Join-Path $root $Target
$build  = Join-Path $root "build/$Target"
$zip    = Join-Path $root "lambda-$Target.zip"
$reqs   = Join-Path $root $cfg.Requirements

if (-not (Test-Path (Join-Path $src "lambda_function.py"))) { throw "$Target/lambda_function.py not found" }

Write-Host "Target: $Target  ->  $FunctionName" -ForegroundColor Cyan
Write-Host "Cleaning previous build..."
if (Test-Path $build) { Remove-Item $build -Recurse -Force }
if (Test-Path $zip)   { Remove-Item $zip -Force }
New-Item -ItemType Directory -Path $build | Out-Null

# pip is skipped when the requirements file has no real entries (the v1
# placeholder), since there is nothing to install.
$hasDeps = Test-Path $reqs
if ($hasDeps) { $hasDeps = [bool](Get-Content $reqs | Where-Object { $_ -match '^\s*[^#\s]' }) }
if ($hasDeps) {
    Write-Host "Installing dependencies as Linux x86_64 wheels for Python $PythonVersion..."
    python -m pip install `
        -r $reqs `
        --target $build `
        --platform manylinux2014_x86_64 `
        --python-version $PythonVersion `
        --only-binary=:all: `
        --quiet
    if (-not $?) { throw "pip install failed" }
} else {
    Write-Host "No third-party dependencies for $Target."
}

Write-Host "Copying source..."
# This version's own folder (handler + any private modules), minus build metadata.
Get-ChildItem $src -Force | Where-Object { $_.Name -notin @("requirements.txt", "__pycache__") } |
    ForEach-Object { Copy-Item $_.FullName -Destination $build -Recurse }
foreach ($file in $cfg.SharedFiles) { Copy-Item (Join-Path $root $file) -Destination $build }
foreach ($dir in $cfg.SharedDirs)   { Copy-Item (Join-Path $root $dir) -Destination $build -Recurse }

Write-Host "Stripping caches..."
Get-ChildItem $build -Recurse -Directory -Filter "__pycache__" |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Belt and braces: .env is never copied above, but fail loudly if it ever is.
if (Test-Path (Join-Path $build ".env")) { throw ".env ended up in the build - aborting" }

Write-Host "Zipping..."
# Python's zipfile rather than Compress-Archive: Windows PowerShell 5.1 writes
# backslash path separators into the archive, which is wrong for a Linux runtime.
python -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])" ($zip -replace '\.zip$', '') $build
if (-not $?) { throw "zip failed" }

$sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 2)
Write-Host "Built $zip ($sizeMb MB)"
if ($sizeMb -gt 50) {
    Write-Host "WARNING: over 50 MB - too large for direct upload; upload via S3 instead." -ForegroundColor Yellow
}

if ($Deploy) {
    Write-Host "Deploying to $FunctionName..." -ForegroundColor Cyan
    aws lambda update-function-code --function-name $FunctionName --zip-file "fileb://$zip" `
        --region $Region --profile $ProfileName --output text --query "LastUpdateStatus"
    if ($LASTEXITCODE -ne 0) { throw "update-function-code failed" }
    aws lambda wait function-updated --function-name $FunctionName --region $Region --profile $ProfileName
    if ($LASTEXITCODE -ne 0) { throw "function did not reach Updated state" }
    Write-Host "Deployed $Target to $FunctionName." -ForegroundColor Green
} else {
    Write-Host "Not deployed (add -Deploy to push to $FunctionName)."
}
