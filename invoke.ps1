# Invoke the triage Lambda and print the verdict.
#
#   .\invoke.ps1 blackstonegriddles.ca blackstone.com
#   .\invoke.ps1 paypa1-secure.com paypal.com -Raw
#
# Credentials come from the named SSO profile, so nothing is stored here.

param(
    [Parameter(Mandatory, Position = 0)][string]$Candidate,
    [Parameter(Mandatory, Position = 1)][string]$Brand,
    [string]$FunctionName = "coen424-triage-v2-agent",
    [string]$ProfileName = "coen424-deploy",
    [switch]$Raw
)

$ErrorActionPreference = "Stop"

$payloadFile  = Join-Path $env:TEMP "triage-payload.json"
$responseFile = Join-Path $env:TEMP "triage-response.json"

try {
    # ASCII, written directly rather than via Out-File: PowerShell's default
    # UTF-8 emits a BOM that the Lambda payload parser rejects as invalid JSON.
    $payload = @{ domain = $Candidate; brand = $Brand } | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($payloadFile, $payload, [System.Text.Encoding]::ASCII)

    Write-Host "Invoking $FunctionName for $Candidate (brand: $Brand)..." -ForegroundColor Cyan

    # --cli-read-timeout 0 disables the CLI's 60s read timeout. Without it a
    # run lasting over 60s is silently retried, producing a second concurrent
    # execution: two billed runs and two stored records from one invoke. The
    # function's own 120s timeout is the real bound.
    $cliOutput = aws lambda invoke `
        --function-name $FunctionName `
        --payload "file://$payloadFile" `
        --cli-binary-format raw-in-base64-out `
        --cli-read-timeout 0 `
        --profile $ProfileName `
        $responseFile 2>&1 | Out-String

    if ($LASTEXITCODE -ne 0) {
        Write-Host "AWS CLI call failed:" -ForegroundColor Red
        Write-Host $cliOutput
        if ($cliOutput -match "Token has expired|refresh failed|SSOError") {
            Write-Host "Session expired. Run:" -ForegroundColor Yellow
            Write-Host "  aws sso login --profile $ProfileName" -ForegroundColor Yellow
        }
        exit 1
    }

    $rawResponse = Get-Content $responseFile -Raw

    if ($Raw) {
        Write-Host $rawResponse
        exit 0
    }

    $response = $rawResponse | ConvertFrom-Json

    # An unhandled exception inside the function returns this shape instead of
    # ours - surface it plainly rather than letting it parse as an empty verdict.
    if ($response.PSObject.Properties.Name -contains "errorMessage") {
        Write-Host "`nThe function raised an error:" -ForegroundColor Red
        Write-Host "  $($response.errorType): $($response.errorMessage)"
        Write-Host "`nLogs:" -ForegroundColor Yellow
        Write-Host "  aws logs tail /aws/lambda/$FunctionName --since 5m --profile $ProfileName"
        exit 1
    }

    $body = $response.body | ConvertFrom-Json

    if ($response.statusCode -ne 200) {
        Write-Host "`nHTTP $($response.statusCode): $($body.error)" -ForegroundColor Red
        if ($body.verdict) { Write-Host "  (a verdict was produced but not stored)" }
        exit 1
    }

    $tier = if ($body.risk_tier) { $body.risk_tier.ToUpper() } else { "NO VERDICT" }
    $colour = switch ($body.risk_tier) {
        "critical" { "Red" }
        "high"     { "Red" }
        "medium"   { "Yellow" }
        "low"      { "Green" }
        "benign"   { "Green" }
        default    { "Gray" }
    }

    Write-Host ""
    Write-Host "$($body.domain)  vs  $($body.brand)" -ForegroundColor White
    Write-Host "  Risk      : " -NoNewline; Write-Host "$tier ($($body.confidence) confidence)" -ForegroundColor $colour
    Write-Host "  Action    : $($body.recommended_action)"
    Write-Host "  Duration  : $($body.duration_ms) ms"
    Write-Host "  Tokens    : $($body.input_tokens) in / $($body.output_tokens) out"
    Write-Host "  Tools     : $($body.tools_called -join ', ')"
    Write-Host "  Run ID    : $($body.run_id)"

    if ($body.summary) {
        Write-Host "`nSummary" -ForegroundColor White
        Write-Host "  $($body.summary)"
    }

    if ($body.evidence) {
        Write-Host "`nEvidence" -ForegroundColor White
        foreach ($item in $body.evidence) { Write-Host "  - $item" }
    }

    if ($body.error) {
        Write-Host "`nRun error: $($body.error)" -ForegroundColor Yellow
    }

    Write-Host ""
}
finally {
    Remove-Item $payloadFile, $responseFile -ErrorAction SilentlyContinue
}
