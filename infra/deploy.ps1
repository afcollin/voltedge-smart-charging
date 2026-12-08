<#
.SYNOPSIS
    Udruller VoltEdge Smart Charging til Azure: staging og production i Container Apps.

.DESCRIPTION
    1. Registrerer resource providers og opretter resource group
    2. Udruller den fælles infrastruktur og miljøernes hemmeligheder fra main.bicep (uden apps)
    3. Opretter en databaserolle pr. miljø (infra/create_db_roles.py) via en midlertidig firewallregel
    4. Importerer det testede image fra GitHub Container Registry til Azure Container Registry.
       Kører app'erne allerede, genbruges deres images (build once, deploy many)
    5. Udruller igen, nu med Container Apps
    6. Opretter GitHub Environments (production kræver godkendelse) og sætter variablerne til OIDC-deploy

    Scriptet kan køres igen, fx efter ændringer i Bicep. Eksisterende hemmeligheder genbruges,
    medmindre -RotateSecrets angives.

.EXAMPLE
    ./infra/deploy.ps1
#>
param(
    # francecentral: Azure for Students tillader kun fem EU-regioner, og PostgreSQL B1ms afvises i flere af dem
    [string]$Location = "francecentral",
    # Regioner til PostgreSQL i prioriteret rækkefølge. Azure afviser i perioder B1ms i en region (SkuNotAvailable)
    [string[]]$PostgresLocations = @("swedencentral", "polandcentral", "austriaeast", "francecentral"),
    [string]$ResourceGroup = "rg-voltedge-smart-charging",
    [string]$GitHubRepo = "afcollin/voltedge-smart-charging",
    # Image-tag i GHCR, der importeres første gang (pipelinen publicerer latest og sha-<commit>)
    [string]$ImageTag = "latest",
    # GitHub-brugere, der kan godkende deploy til production. Den, der starter et deploy, kan aldrig selv
    # godkende det (prevent_self_review). Hele gruppen kan godkende, så et deploy aldrig venter på én bestemt person
    [string[]]$ProductionReviewers = @("afcollin", "SimonKjaer", "Jonas-AI-forecast", "JonathanFribert", "Oshe0001"),
    [switch]$RotateSecrets,
    # Kun trin 1-3 (database, Key Vault, identiteter), fx før pipelinen har publiceret det første image
    [switch]$InfraOnly
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
foreach ($dir in "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin", "C:\Program Files\GitHub CLI") {
    if ((Test-Path $dir) -and ($env:Path -notlike "*$dir*")) { $env:Path = "$dir;$env:Path" }
}

function Invoke-Native {
    # Stopper scriptet, hvis et eksternt program (az, gh, python) fejler
    $output = & $args[0] @($args | Select-Object -Skip 1)
    if ($LASTEXITCODE -ne 0) { throw "Kommandoen fejlede: $($args[0]) $($args[1]) $($args[2])" }
    return $output
}

function Invoke-Optional {
    # Til opslag, der godt maa fejle (fx naar en ressource ikke findes endnu). Returnerer $null ved fejl.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & $args[0] @($args | Select-Object -Skip 1) 2>$null
        if ($LASTEXITCODE -eq 0 -and $output) { return ($output | Out-String).Trim() } else { return $null }
    } finally {
        $ErrorActionPreference = $previous
    }
}

function New-Secret([int]$Length = 32) {
    $alphabet = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    $bytes = New-Object byte[] $Length
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return -join ($bytes | ForEach-Object { $alphabet[$_ % $alphabet.Length] })
}

function Get-Secret([string]$Vault, [string]$Name, [string]$Prefix = "") {
    # Genbrug en eksisterende hemmelighed fra Key Vault, eller lav en ny
    if ($Vault -and -not $RotateSecrets) {
        $value = Invoke-Optional az keyvault secret show --vault-name $Vault --name $Name --query value -o tsv
        if ($value) { return $value }
    }
    return $Prefix + (New-Secret 32)
}

function Invoke-Deployment([hashtable]$Parameters) {
    # Hemmelighederne skrives til en midlertidig parameterfil, saa de ikke staar i proceslisten eller loggen
    $file = Join-Path $env:TEMP "voltedge-params-$([guid]::NewGuid()).json"
    $content = @{ '$schema' = "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#"; contentVersion = "1.0.0.0"; parameters = @{} }
    foreach ($key in $Parameters.Keys) { $content.parameters[$key] = @{ value = $Parameters[$key] } }
    [System.IO.File]::WriteAllText($file, ($content | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding $false))
    try {
        $json = Invoke-Native az deployment group create --resource-group $ResourceGroup --name "voltedge-$(Get-Date -Format yyyyMMdd-HHmmss)" `
            --template-file (Join-Path $PSScriptRoot "main.bicep") --parameters "@$file" --query properties.outputs -o json --only-show-errors
        return ($json | Out-String | ConvertFrom-Json)
    } finally {
        Remove-Item $file -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "`n== 1/6 Abonnement og resource group ==" -ForegroundColor Cyan
$account = Invoke-Native az account show -o json | Out-String | ConvertFrom-Json
Write-Host "Abonnement: $($account.name)  Bruger: $($account.user.name)"
foreach ($provider in "Microsoft.App", "Microsoft.OperationalInsights", "Microsoft.ContainerRegistry",
                      "Microsoft.DBforPostgreSQL", "Microsoft.KeyVault", "Microsoft.ManagedIdentity", "Microsoft.Insights") {
    Invoke-Native az provider register --namespace $provider --wait --only-show-errors | Out-Null
}
Invoke-Native az group create --name $ResourceGroup --location $Location --tags project=voltedge-smart-charging -o none
$adminPrincipalId = Invoke-Optional az ad signed-in-user show --query id -o tsv
if (-not $adminPrincipalId) { $adminPrincipalId = "" }

$vault = Invoke-Optional az keyvault list --resource-group $ResourceGroup --query "[0].name" -o tsv
$secrets = @{
    dbAdminPassword          = Get-Secret $vault "db-admin-password" "Aa1"
    stagingDbPassword        = Get-Secret $vault "staging-db-password" "Aa1"
    productionDbPassword     = Get-Secret $vault "production-db-password" "Aa1"
    stagingDeviceApiKey      = Get-Secret $vault "staging-device-api-key"
    stagingOperatorApiKey    = Get-Secret $vault "staging-operator-api-key"
    productionDeviceApiKey   = Get-Secret $vault "production-device-api-key"
    productionOperatorApiKey = Get-Secret $vault "production-operator-api-key"
}

$githubOwnerId = (Invoke-Native gh api "repos/$GitHubRepo" --jq .owner.id | Out-String).Trim()
$githubRepoId = (Invoke-Native gh api "repos/$GitHubRepo" --jq .id | Out-String).Trim()
$parameters = $secrets + @{
    location         = $Location
    githubRepo       = $GitHubRepo
    githubOwnerId    = $githubOwnerId
    githubRepoId     = $githubRepoId
    alertEmail       = $account.user.name   # alarmer fra production sendes til den, der udruller
    adminPrincipalId = $adminPrincipalId
}

Write-Host "`n== 2/6 Infrastruktur (Bicep): registry, database, Key Vault, identiteter ==" -ForegroundColor Cyan
Write-Host "PostgreSQL tager typisk 5-10 minutter foerste gang..."
# Findes serveren allerede, bruges dens region. Ellers prøves regionerne i rækkefølge.
$existingRegion = Invoke-Optional az postgres flexible-server list --resource-group $ResourceGroup --query "[?state=='Ready'] | [0].location" -o tsv
$candidates = if ($existingRegion) { @(($existingRegion -replace " ", "").ToLower()) } else { $PostgresLocations }
$outputs = $null
foreach ($candidate in $candidates) {
    try {
        $parameters.postgresLocation = $candidate
        $outputs = Invoke-Deployment ($parameters + @{ deployApps = $false })
        Write-Host "PostgreSQL kører i $candidate"
        break
    } catch {
        Write-Host "PostgreSQL kunne ikke oprettes i $candidate (typisk SkuNotAvailable) - prøver næste region" -ForegroundColor Yellow
    }
}
if (-not $outputs) { throw "PostgreSQL kunne ikke oprettes i nogen af regionerne: $($PostgresLocations -join ', ')" }
$acrName = $outputs.acrName.value
$loginServer = $outputs.acrLoginServer.value
$postgresServer = $outputs.postgresServerName.value

Write-Host "`n== 3/6 Databaseroller pr. miljoe ==" -ForegroundColor Cyan
$myIp = (Invoke-RestMethod -Uri "https://api.ipify.org" -TimeoutSec 15).Trim()
Invoke-Native az postgres flexible-server firewall-rule create --resource-group $ResourceGroup --server-name $postgresServer `
    --name deploy-script --start-ip-address $myIp --end-ip-address $myIp --only-show-errors -o none
try {
    $env:PGHOST = $outputs.postgresFqdn.value
    $env:PGADMIN = "voltedgeadmin"
    $env:PGADMINPASSWORD = $secrets.dbAdminPassword
    $env:STAGING_DB_PASSWORD = $secrets.stagingDbPassword
    $env:PRODUCTION_DB_PASSWORD = $secrets.productionDbPassword
    $python = Join-Path $repoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $python)) { $python = "python" }
    Invoke-Native $python (Join-Path $PSScriptRoot "create_db_roles.py")
} finally {
    foreach ($name in "PGADMINPASSWORD", "STAGING_DB_PASSWORD", "PRODUCTION_DB_PASSWORD") { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
    # Firewallreglen fjernes altid igen, saa databasen kun kan naas fra Azure
    Invoke-Native az postgres flexible-server firewall-rule delete --resource-group $ResourceGroup --server-name $postgresServer `
        --name deploy-script --yes --only-show-errors | Out-Null
}

if ($InfraOnly) {
    Write-Host "`nInfrastrukturen er klar. Kør scriptet igen uden -InfraOnly, når pipelinen har publiceret et image." -ForegroundColor Green
    return
}

Write-Host "`n== 4/6 Images ==" -ForegroundColor Cyan
$images = @{}
foreach ($stage in "staging", "production") {
    $appName = $outputs."$($stage)AppName".value
    $running = Invoke-Optional az containerapp show --name $appName --resource-group $ResourceGroup --query "properties.template.containers[0].image" -o tsv
    if ($running) {
        $images[$stage] = $running
        Write-Host "$stage genbruger det koerende image: $running"
    }
}
if ($images.Count -lt 2) {
    $source = "ghcr.io/$($GitHubRepo.ToLower()):$ImageTag"
    $target = "voltedge-smart-charging:$ImageTag"
    Invoke-Native az acr import --name $acrName --source $source --image $target --force --only-show-errors | Out-Null
    Write-Host "Importeret fra GHCR: $source -> $loginServer/$target"
    foreach ($stage in "staging", "production") { if (-not $images[$stage]) { $images[$stage] = "$loginServer/$target" } }
}

Write-Host "`n== 5/6 Container Apps ==" -ForegroundColor Cyan
$outputs = Invoke-Deployment ($parameters + @{ deployApps = $true; stagingImage = $images.staging; productionImage = $images.production })

Write-Host "`n== 6/6 GitHub Environments og variabler til OIDC-deploy ==" -ForegroundColor Cyan
$reviewers = @()
foreach ($login in $ProductionReviewers) {
    $id = Invoke-Optional gh api "users/$login" --jq .id
    if ($id) { $reviewers += @{ type = "User"; id = [int]$id } }
}
$settings = @{
    staging    = @{ deployment_branch_policy = @{ protected_branches = $true; custom_branch_policies = $false } }
    production = @{ reviewers = $reviewers; prevent_self_review = $true; deployment_branch_policy = @{ protected_branches = $true; custom_branch_policies = $false } }
}
foreach ($stage in "staging", "production") {
    $file = Join-Path $env:TEMP "voltedge-env-$stage.json"
    [System.IO.File]::WriteAllText($file, ($settings[$stage] | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding $false))
    Invoke-Native gh api -X PUT "repos/$GitHubRepo/environments/$stage" --input $file | Out-Null
    Remove-Item $file -Force
    Invoke-Native gh variable set AZURE_CONTAINERAPP_NAME --env $stage --body $outputs."$($stage)AppName".value --repo $GitHubRepo | Out-Null
}
$variables = @{
    AZURE_CLIENT_ID       = $outputs.githubClientId.value
    AZURE_TENANT_ID       = $account.tenantId
    AZURE_SUBSCRIPTION_ID = $account.id
    AZURE_RESOURCE_GROUP  = $ResourceGroup
    AZURE_ACR_NAME        = $acrName
}
foreach ($name in $variables.Keys) {
    Invoke-Native gh variable set $name --body $variables[$name] --repo $GitHubRepo | Out-Null
}
Write-Host "Environments: staging (automatisk), production (godkendes af en anden end den, der startede deployet: $($ProductionReviewers -join ', '))"

Write-Host "`nFaerdig." -ForegroundColor Green
Write-Host "Staging:     $($outputs.stagingUrl.value)/docs"
Write-Host "Production:  $($outputs.productionUrl.value)/docs"
Write-Host "Noegler:     az keyvault secret show --vault-name $($outputs.keyVaultName.value) --name production-operator-api-key --query value -o tsv"
