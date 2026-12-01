# Migrate the real API (coen424-triage-api) so POST /triage resolves its Lambda
# through a stage variable, ready for a v1/v2 canary. Live behaviour stays v2.
#
#   .\scripts\migrate_prod_stage_variable.ps1 preflight   # read-only checks
#   .\scripts\migrate_prod_stage_variable.ps1 apply       # do the migration
#   .\scripts\migrate_prod_stage_variable.ps1 verify      # wait for propagation, then test live
#   .\scripts\migrate_prod_stage_variable.ps1 monitoring  # detailed CloudWatch metrics on prod
#   .\scripts\migrate_prod_stage_variable.ps1 rollback    # restore the saved deployment + URI
#
# Order matters. The integration URI is API-level config, but a stage only uses
# it after the next deployment. So: grant invoke permission, set the stage
# variable (no live effect yet), change the URI (no live effect yet), prove both
# functions resolve with test-invoke, and only then deploy.
#
# The 180 s integration timeout is preserved by patching only /uri (a full
# put-integration would reset it to the 29 s default).

param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateSet("preflight", "apply", "verify", "monitoring", "rollback")]
    [string]$Action,
    [string]$ApiId = "p8mtldhz88",
    [string]$ResourceId = "qabyu3",              # /triage
    [string]$StageName = "prod",
    # The deployment live before the migration. Rollback restores it, and apply
    # refuses to run if the stage is not on it (someone else changed the API).
    [string]$SavedDeployment = "j9z3zk",
    [string]$V1 = "coen424-triage-v1-agent",
    [string]$V2 = "coen424-triage-v2-agent",
    [string]$ProfileName = "coen424-deploy",
    [string]$Region = "us-east-1",
    [int]$WaitSeconds = 180
)

$ErrorActionPreference = "Stop"

function Invoke-Aws {
    $out = & aws @args --profile $ProfileName --region $Region --output json
    if ($LASTEXITCODE -ne 0) { throw "aws $($args[0..1] -join ' ') failed" }
    if ($out) { return ($out | Out-String | ConvertFrom-Json) }
}

# Complex arguments go through a JSON file: Windows PowerShell 5.1 mangles
# embedded quotes on native command lines, and the URI contains ${...}.
function Invoke-AwsJson($service, $operation, $payload) {
    $file = Join-Path $env:TEMP "aws-input-$([guid]::NewGuid().ToString('N')).json"
    try {
        [System.IO.File]::WriteAllText($file, ($payload | ConvertTo-Json -Depth 6), [System.Text.Encoding]::ASCII)
        return Invoke-Aws $service $operation --cli-input-json "file://$file"
    } finally { Remove-Item $file -ErrorAction SilentlyContinue }
}

$account = (Invoke-Aws sts get-caller-identity).Account
$fnPrefix = "arn:aws:lambda:${Region}:${account}:function:"
# Single quotes: ${stageVariables.fn} must reach API Gateway literally.
$varUri  = 'arn:aws:apigateway:' + $Region + ':lambda:path/2015-03-31/functions/' + $fnPrefix + '${stageVariables.fn}/invocations'
$v2Uri   = 'arn:aws:apigateway:' + $Region + ':lambda:path/2015-03-31/functions/' + $fnPrefix + $V2 + '/invocations'

function Get-Stage       { Invoke-Aws apigateway get-stage --rest-api-id $ApiId --stage-name $StageName }
function Get-Integration { Invoke-Aws apigateway get-integration --rest-api-id $ApiId --resource-id $ResourceId --http-method POST }
function Show($label, $value) { Write-Host ("  {0,-26} {1}" -f $label, $value) }

function Test-Invoke($fn, $body) {
    $r = Invoke-AwsJson apigateway test-invoke-method @{
        restApiId = $ApiId; resourceId = $ResourceId; httpMethod = "POST"
        body = $body; stageVariables = @{ fn = $fn }
    }
    return $r
}

switch ($Action) {

    "preflight" {
        $stage = Get-Stage; $int = Get-Integration
        Write-Host "Stage '$StageName'" -ForegroundColor Cyan
        Show "deploymentId" $stage.deploymentId
        Show "stage variables" ($(if ($stage.variables) { ($stage.variables | ConvertTo-Json -Compress) } else { "(none)" }))
        Show "canary" ($(if ($stage.canarySettings) { "PRESENT" } else { "none" }))
        Write-Host "POST /triage integration" -ForegroundColor Cyan
        Show "type" $int.type
        Show "timeoutInMillis" $int.timeoutInMillis
        Show "uses stage variable" ($int.uri -like '*stageVariables*')
        Show "target" ($int.uri -replace '.*function:', '' -replace '/invocations', '')
        Write-Host "Lambda functions" -ForegroundColor Cyan
        foreach ($fn in @($V1, $V2)) {
            $f = Invoke-Aws lambda get-function --function-name $fn
            $tags = ($f.Configuration.FunctionName + " tags: " + (($f.Tags.PSObject.Properties | ForEach-Object { "[$($_.Name)]=$($_.Value)" }) -join " "))
            Show $fn ("state=" + $f.Configuration.State + ", timeout=" + $f.Configuration.Timeout + "s, mem=" + $f.Configuration.MemorySize)
            Show "  tags" (($f.Tags.PSObject.Properties | ForEach-Object { "[$($_.Name)]=$($_.Value)" }) -join " ")
            $odd = $f.Tags.PSObject.Properties.Name | Where-Object { $_ -ne $_.Trim() }
            if ($odd) { Write-Host "  WARNING: tag key has stray whitespace: '$odd'" -ForegroundColor Yellow }
        }
        $ready = ($stage.deploymentId -eq $SavedDeployment) -and (-not $stage.canarySettings) -and ($int.uri -notlike '*stageVariables*')
        Write-Host ""
        if ($ready) { Write-Host "Ready to migrate (stage is on the saved deployment $SavedDeployment, no canary, URI still hardcoded)." -ForegroundColor Green }
        else { Write-Host "Stage is not in the expected pre-migration state - review above before running apply." -ForegroundColor Yellow }
    }

    "apply" {
        $stage = Get-Stage; $int = Get-Integration
        if ($stage.deploymentId -ne $SavedDeployment) { throw "Stage is on deployment $($stage.deploymentId), expected $SavedDeployment. Aborting - review with preflight." }
        if ($stage.canarySettings)                    { throw "Stage already has a canary. Aborting." }
        if ($int.uri -like '*stageVariables*')        { throw "Integration already uses a stage variable. Aborting." }

        Write-Host "1/6 Granting API Gateway permission to invoke $V1..." -ForegroundColor Cyan
        $sid = "apigw-$ApiId-triage"
        try {
            Invoke-Aws lambda add-permission --function-name $V1 --statement-id $sid --action lambda:InvokeFunction `
                --principal apigateway.amazonaws.com `
                --source-arn "arn:aws:execute-api:${Region}:${account}:${ApiId}/*/POST/triage" | Out-Null
        } catch { Write-Host "   (permission may already exist - continuing)" -ForegroundColor Yellow }

        Write-Host "2/6 Setting stage variable fn=$V2 on '$StageName' (no live effect: deployment still hardcoded)..." -ForegroundColor Cyan
        Invoke-AwsJson apigateway update-stage @{ restApiId = $ApiId; stageName = $StageName
            # "replace", not "add": API Gateway rejects "add" for stage variables
            # but "replace" creates the key when it does not exist yet.
            patchOperations = @(@{ op = "replace"; path = "/variables/fn"; value = $V2 }) } | Out-Null

        Write-Host "3/6 Changing the integration URI to use the stage variable (no live effect until deployed)..." -ForegroundColor Cyan
        Invoke-AwsJson apigateway update-integration @{ restApiId = $ApiId; resourceId = $ResourceId; httpMethod = "POST"
            patchOperations = @(@{ op = "replace"; path = "/uri"; value = $varUri }) } | Out-Null
        $after = Get-Integration
        if ($after.timeoutInMillis -ne $int.timeoutInMillis) { throw "Timeout changed from $($int.timeoutInMillis) to $($after.timeoutInMillis)!" }
        Show "timeout preserved" "$($after.timeoutInMillis) ms"

        Write-Host "4/6 test-invoke through the new integration, v1 (free: placeholder)..." -ForegroundColor Cyan
        $t1 = Test-Invoke $V1 '{"domain":"example-login.com","brand":"example.com"}'
        Show "v1 status" $t1.status
        if ($t1.status -ne 200 -or $t1.body -notlike '*Placeholder v1*') { throw "v1 did not answer through the stage variable: $($t1.body)" }

        Write-Host "5/6 test-invoke, v2 with an invalid body (free: handler returns 400 before any model call)..." -ForegroundColor Cyan
        $t2 = Test-Invoke $V2 '{}'
        Show "v2 status" $t2.status
        if ($t2.status -ne 400 -or $t2.body -notlike '*must be non-empty strings*') { throw "v2 did not answer through the stage variable: $($t2.body)" }

        Write-Host "6/6 Deploying to '$StageName' (no canary; traffic stays on v2)..." -ForegroundColor Cyan
        $dep = Invoke-Aws apigateway create-deployment --rest-api-id $ApiId --stage-name $StageName `
            --description "migrate POST /triage to stage-variable integration (fn=$V2)"
        Show "new deployment" $dep.id
        Write-Host "`nDone. Run 'verify' (waits ~$WaitSeconds s for propagation). Rollback: .\scripts\migrate_prod_stage_variable.ps1 rollback" -ForegroundColor Green
    }

    "verify" {
        $stage = Get-Stage
        Show "stage deployment" $stage.deploymentId
        Show "stage variables" ($stage.variables | ConvertTo-Json -Compress)
        $url = "https://$ApiId.execute-api.$Region.amazonaws.com/$StageName/triage"
        Write-Host "Waiting $WaitSeconds s for the deployment to propagate..." -ForegroundColor Cyan
        Start-Sleep -Seconds $WaitSeconds
        Write-Host "Free check (invalid body, expect 400 from the handler)..." -ForegroundColor Cyan
        try { Invoke-WebRequest -Method Post -Uri $url -ContentType "application/json" -Body '{}' -UseBasicParsing | Out-Null; Write-Host "  unexpected 200" -ForegroundColor Yellow }
        catch { $code = [int]$_.Exception.Response.StatusCode; Show "status" $code; if ($code -ne 400) { throw "expected 400, got $code" } }
        Write-Host "One real analysis (small token cost)..." -ForegroundColor Cyan
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $r = Invoke-WebRequest -Method Post -Uri $url -ContentType "application/json" -UseBasicParsing -TimeoutSec 175 `
            -Body '{"domain":"paypa1-secure.com","brand":"paypal.com"}'
        $j = $r.Content | ConvertFrom-Json
        Show "status / time" "$($r.StatusCode) in $([math]::Round($sw.Elapsed.TotalSeconds,1))s"
        Show "risk_tier / error" "$($j.risk_tier) / [$($j.error)]"
        Show "tools" ($j.tools_called -join ", ")
        if ($r.StatusCode -ne 200 -or $j.error) { throw "live analysis did not succeed" }
        Write-Host "`nLive API is serving v2 through the stage variable." -ForegroundColor Green
    }

    "monitoring" {
        Write-Host "Enabling detailed CloudWatch metrics for all methods on '$StageName' (no deployment needed)..." -ForegroundColor Cyan
        Invoke-AwsJson apigateway update-stage @{ restApiId = $ApiId; stageName = $StageName
            patchOperations = @(@{ op = "replace"; path = "/*/*/metrics/enabled"; value = "true" }) } | Out-Null
        $s = Get-Stage
        Show "methodSettings" ($s.methodSettings | ConvertTo-Json -Compress -Depth 4)
        Write-Host "Detailed metrics are billed like custom metrics; turn off with value=false when the project ends." -ForegroundColor Yellow
    }

    "rollback" {
        Write-Host "Restoring deployment $SavedDeployment and the hardcoded v2 URI..." -ForegroundColor Yellow
        Invoke-AwsJson apigateway update-stage @{ restApiId = $ApiId; stageName = $StageName
            patchOperations = @(@{ op = "replace"; path = "/deploymentId"; value = $SavedDeployment }) } | Out-Null
        Invoke-AwsJson apigateway update-integration @{ restApiId = $ApiId; resourceId = $ResourceId; httpMethod = "POST"
            patchOperations = @(@{ op = "replace"; path = "/uri"; value = $v2Uri }) } | Out-Null
        Show "stage deployment" (Get-Stage).deploymentId
        Show "timeout" "$((Get-Integration).timeoutInMillis) ms"
        Write-Host "Rolled back. Allow ~2-3 minutes to take effect." -ForegroundColor Green
    }
}
