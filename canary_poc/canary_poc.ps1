# Proof of concept: API Gateway stage canary splitting traffic between two
# Lambda functions, using a throwaway REST API. Touches nothing in the real
# API (p8mtldhz88) or the real Lambda.
#
#   .\canary_poc.ps1 setup                  # 2 stub Lambdas + new API, canary at 20%
#   .\canary_poc.ps1 test -Count 40         # fire requests, tally v1 vs v2
#   .\canary_poc.ps1 step -Percent 50       # change the canary share
#   .\canary_poc.ps1 rollback               # canary share -> 0 (all base traffic)
#   .\canary_poc.ps1 promote                # canary becomes the new base
#   .\canary_poc.ps1 teardown               # delete the API and both functions
#
# Design: the integration URI contains ${stageVariables.fn}. The stage variable
# fn names the base function (v1); the canary overrides it with v2.
# Rollback/promote therefore never touch Lambda, only the stage.
#
# NOTE: coen424-deploy was previously denied apigateway:GET. Creating an API
# needs apigateway write access, so you may need a broader profile for this.

param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateSet("setup", "test", "step", "rollback", "promote", "teardown")]
    [string]$Action,
    [int]$Percent = 20,
    [int]$Count = 40,
    [string]$ProfileName = "coen424-deploy",
    [string]$Region = "us-east-1",
    # Execution role for the stub functions. Defaults to the real v2 function's
    # role, which already has CloudWatch Logs permissions.
    [string]$RoleArn = "",
    [string]$ApiName = "coen424-canary-poc",
    [string]$StageName = "poc"
)

$ErrorActionPreference = "Stop"
$V1 = "coen424-poc-v1"
$V2 = "coen424-poc-v2"

function Invoke-Aws {
    $out = & aws @args --profile $ProfileName --region $Region --output json
    if ($LASTEXITCODE -ne 0) { throw "aws $($args[0..1] -join ' ') failed" }
    if ($out) { return ($out | Out-String | ConvertFrom-Json) }
}

function Get-ApiId {
    $apis = Invoke-Aws apigateway get-rest-apis
    $match = @($apis.items | Where-Object { $_.name -eq $ApiName })
    if ($match.Count -eq 0) { return $null }
    return $match[0].id
}

function Require-ApiId {
    $id = Get-ApiId
    if (-not $id) { throw "API '$ApiName' not found - run setup first." }
    return $id
}

function Get-Stage($apiId) { Invoke-Aws apigateway get-stage --rest-api-id $apiId --stage-name $StageName }

switch ($Action) {

    "setup" {
        if (Get-ApiId) { throw "API '$ApiName' already exists. Run teardown first." }

        $account = (Invoke-Aws sts get-caller-identity).Account
        if (-not $RoleArn) {
            $RoleArn = (Invoke-Aws lambda get-function-configuration --function-name coen424-triage-v2-agent).Role
        }
        Write-Host "Account $account, role $RoleArn" -ForegroundColor Cyan

        # --- two stub functions from one source file ---------------------
        $zip = Join-Path $env:TEMP "canary-poc-stub.zip"
        if (Test-Path $zip) { Remove-Item $zip -Force }
        Compress-Archive -Path (Join-Path $PSScriptRoot "stub_lambda.py") -DestinationPath $zip -Force

        foreach ($pair in @(@($V1, "v1"), @($V2, "v2"))) {
            $name = $pair[0]; $label = $pair[1]
            Write-Host "Creating function $name..." -ForegroundColor Cyan
            Invoke-Aws lambda create-function `
                --function-name $name `
                --runtime python3.13 `
                --handler stub_lambda.handler `
                --role $RoleArn `
                --zip-file "fileb://$zip" `
                --environment "Variables={VERSION=$label}" `
                --tags "version=$label,project=coen424,purpose=canary-poc" | Out-Null
            Invoke-Aws lambda wait function-active-v2 --function-name $name | Out-Null
        }

        # --- new REST API: POST /triage -> Lambda proxy via stage variable
        Write-Host "Creating REST API..." -ForegroundColor Cyan
        $apiId = (Invoke-Aws apigateway create-rest-api --name $ApiName --endpoint-configuration "types=REGIONAL").id
        $rootId = (Invoke-Aws apigateway get-resources --rest-api-id $apiId).items[0].id
        $resId = (Invoke-Aws apigateway create-resource --rest-api-id $apiId --parent-id $rootId --path-part triage).id

        Invoke-Aws apigateway put-method --rest-api-id $apiId --resource-id $resId `
            --http-method POST --authorization-type NONE | Out-Null

        # Single quotes keep ${stageVariables.fn} literal for API Gateway.
        $uri = 'arn:aws:apigateway:' + $Region + ':lambda:path/2015-03-31/functions/arn:aws:lambda:' +
               $Region + ':' + $account + ':function:${stageVariables.fn}/invocations'
        Invoke-Aws apigateway put-integration --rest-api-id $apiId --resource-id $resId `
            --http-method POST --type AWS_PROXY --integration-http-method POST --uri $uri | Out-Null

        # With a stage-variable URI, API Gateway will not add invoke permission
        # for you. Grant it per function, scoped to this API only.
        foreach ($name in @($V1, $V2)) {
            Invoke-Aws lambda add-permission --function-name $name `
                --statement-id "apigw-$apiId" --action lambda:InvokeFunction `
                --principal apigateway.amazonaws.com `
                --source-arn "arn:aws:execute-api:${Region}:${account}:${apiId}/*/POST/triage" | Out-Null
        }

        # --- base deployment (v1), then a canary deployment overriding fn=v2
        Write-Host "Deploying stage '$StageName' (base = v1)..." -ForegroundColor Cyan
        Invoke-Aws apigateway create-deployment --rest-api-id $apiId --stage-name $StageName `
            --variables "fn=$V1" | Out-Null

        # CreateDeployment is limited to 1 request per 5 seconds per account.
        Start-Sleep -Seconds 10

        Write-Host "Adding canary ($Percent% -> v2)..." -ForegroundColor Cyan
        Invoke-Aws apigateway create-deployment --rest-api-id $apiId --stage-name $StageName `
            --canary-settings "percentTraffic=$Percent,stageVariableOverrides={fn=$V2}" | Out-Null

        Write-Host "`nReady: https://$apiId.execute-api.$Region.amazonaws.com/$StageName/triage" -ForegroundColor Green
        Write-Host "Next: .\canary_poc.ps1 test"
    }

    "test" {
        $apiId = Require-ApiId
        $url = "https://$apiId.execute-api.$Region.amazonaws.com/$StageName/triage"
        $pct = (Get-Stage $apiId).canarySettings.percentTraffic
        Write-Host "POSTing $Count requests to $url (canary is set to $pct%)..." -ForegroundColor Cyan

        $tally = @{}
        for ($i = 0; $i -lt $Count; $i++) {
            $r = Invoke-RestMethod -Method Post -Uri $url -ContentType "application/json" `
                -Body '{"domain":"example-login.com","brand":"example.com"}'
            $key = $r.summary
            $tally[$key] = 1 + [int]$tally[$key]
        }
        Write-Host ""
        $tally.GetEnumerator() | Sort-Object Name | ForEach-Object {
            "{0,-22} {1,4}  ({2:P0})" -f $_.Name, $_.Value, ($_.Value / $Count)
        }
    }

    "step" {
        $apiId = Require-ApiId
        Invoke-Aws apigateway update-stage --rest-api-id $apiId --stage-name $StageName `
            --patch-operations "op=replace,path=/canarySettings/percentTraffic,value=$Percent" | Out-Null
        Write-Host "Canary share set to $Percent%." -ForegroundColor Green
    }

    "rollback" {
        $apiId = Require-ApiId
        Invoke-Aws apigateway update-stage --rest-api-id $apiId --stage-name $StageName `
            --patch-operations "op=replace,path=/canarySettings/percentTraffic,value=0" | Out-Null
        Write-Host "Rolled back: canary share 0%, all traffic on base (v1)." -ForegroundColor Yellow
    }

    "promote" {
        $apiId = Require-ApiId
        $stage = Get-Stage $apiId
        $canaryDeployment = $stage.canarySettings.deploymentId
        $newFn = $stage.canarySettings.stageVariableOverrides.fn
        if (-not $canaryDeployment) { throw "No canary on stage '$StageName'." }

        # Promotion = canary deployment becomes base, its function override
        # becomes the base stage variable, canary settings removed.
        Invoke-Aws apigateway update-stage --rest-api-id $apiId --stage-name $StageName `
            --patch-operations `
                "op=replace,path=/deploymentId,value=$canaryDeployment" `
                "op=replace,path=/variables/fn,value=$newFn" `
                "op=remove,path=/canarySettings" | Out-Null
        Write-Host "Promoted: all traffic now on $newFn." -ForegroundColor Green
    }

    "teardown" {
        $apiId = Get-ApiId
        if ($apiId) {
            Invoke-Aws apigateway delete-rest-api --rest-api-id $apiId | Out-Null
            Write-Host "Deleted API $apiId."
        }
        foreach ($name in @($V1, $V2)) {
            try { Invoke-Aws lambda delete-function --function-name $name | Out-Null; Write-Host "Deleted $name." }
            catch { Write-Host "Skipped $name (not found)." }
        }
    }
}
