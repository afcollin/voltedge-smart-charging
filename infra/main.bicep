// Infrastructure as Code for VoltEdge Smart Charging i Azure. Udrulles med infra/deploy.ps1.
//
//   Fælles: Container Registry, PostgreSQL Flexible Server, Key Vault, Log Analytics, Container Apps-miljø
//   Pr. miljø (modules/environment.bicep): database + rolle, hemmeligheder, identitet, Container App, alarmer
//
//   GitHub Actions --OIDC (environment: staging/production)--> id-voltedge-github
//       --AcrPush--> Container Registry, --Contributor (kun app'en)--> Container App i det miljø

@description('Azure-region. Skal være tilladt af abonnementets policy.')
param location string = resourceGroup().location

@description('Region for PostgreSQL. Kan afvige, fordi Azure i perioder ikke har kapacitet til B1ms i alle regioner.')
param postgresLocation string = location

@description('GitHub-repo i formatet ejer/navn, som må deploye via OIDC.')
param githubRepo string

@description('GitHub-ejerens og repo\'ets numeriske id (uforanderligt OIDC-subject-format).')
param githubOwnerId string = ''
param githubRepoId string = ''

@description('E-mail, der får besked om alarmer i production. Tom = ingen e-mail.')
param alertEmail string = ''

@description('Opret Container Apps. Første kørsel er false, fordi image\'et skal ligge i registry\'et først.')
param deployApps bool = false
param stagingImage string = ''
param productionImage string = ''

@secure()
@description('Administratoradgangskode til PostgreSQL. Bruges kun af deploy.ps1 til at oprette miljøernes roller.')
param dbAdminPassword string
@secure()
param stagingDbPassword string
@secure()
param productionDbPassword string
@secure()
param stagingDeviceApiKey string
@secure()
param stagingOperatorApiKey string
@secure()
param productionDeviceApiKey string
@secure()
param productionOperatorApiKey string

@description('Objekt-id på den person, der må læse og skifte hemmeligheder i Key Vault. Tom = ingen.')
param adminPrincipalId string = ''

var suffix = uniqueString(resourceGroup().id)
var tags = {
  project: 'voltedge-smart-charging'
  boundedContext: 'load-management'
  course: 'EK-6-semester-eksamen'
}
var roles = {
  acrPush: '8311e382-0749-4cb8-b61a-304f252e45ec'
  keyVaultSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7' // gitleaks:allow
  reader: 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
}
var owner = split(githubRepo, '/')[0]
var repo = split(githubRepo, '/')[1]

// --- GitHub-identitet: må kun logge ind fra repo'ets GitHub Environments -------------------

resource githubIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-voltedge-github'
  location: location
  tags: tags
}

// Subject med ejer- og repo-id (repo:ejer@id/repo@id:...), så et genoprettet repo med samme navn ikke
// overtager tilliden. Det klassiske format oprettes også, fordi GitHub bruger det for ældre repoer.
var subjects = [
  'repo:${githubRepo}:environment:staging'
  'repo:${githubRepo}:environment:production'
  'repo:${owner}@${githubOwnerId}/${repo}@${githubRepoId}:environment:staging'
  'repo:${owner}@${githubOwnerId}/${repo}@${githubRepoId}:environment:production'
]

@batchSize(1) // Azure tillader ikke samtidige ændringer af credentials på samme identitet
resource githubFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [
  for (subject, i) in (empty(githubRepoId) ? take(subjects, 2) : subjects): {
    parent: githubIdentity
    name: 'github-${i}'
    properties: {
      issuer: 'https://token.actions.githubusercontent.com'
      subject: subject
      audiences: ['api://AzureADTokenExchange']
    }
  }
]

// --- Container Registry ------------------------------------------------------------------------

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acrvoltedge${suffix}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false // kun adgang via Entra ID-identiteter
  }
}

resource acrPushForGithub 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, githubIdentity.id, roles.acrPush)
  scope: acr
  properties: {
    principalId: githubIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPush)
  }
}

// GitHub skal kunne læse registry og Container Apps-miljø (az acr login, az containerapp show)
resource readerOnGroupForGithub 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, githubIdentity.id, roles.reader)
  properties: {
    principalId: githubIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.reader)
  }
}

// --- PostgreSQL: én server, en database og en rolle pr. miljø ----------------------------------

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  // Regionen indgår i navnet: Azure reserverer navnet på en server, der fejlede i én region
  name: 'psql-voltedge-${uniqueString(resourceGroup().id, postgresLocation)}'
  location: postgresLocation
  tags: tags
  sku: {
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '16'
    administratorLogin: 'voltedgeadmin'
    administratorLoginPassword: dbAdminPassword
    storage: { storageSizeGB: 32 }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: { mode: 'Disabled' }
    network: { publicNetworkAccess: 'Enabled' }
  }
}

// Kun trafik fra Azure-tjenester. I en rigtig drift: privat netværk (VNet og private endpoint)
resource postgresFirewall 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: postgres
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

// --- Key Vault ---------------------------------------------------------------------------------

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-voltedge-${take(suffix, 9)}'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

resource dbAdminPasswordSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'db-admin-password'
  properties: { value: dbAdminPassword }
}

resource secretsOfficerForAdmin 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(adminPrincipalId)) {
  name: guid(keyVault.id, adminPrincipalId, roles.keyVaultSecretsOfficer)
  scope: keyVault
  properties: {
    principalId: adminPrincipalId
    principalType: 'User'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsOfficer)
  }
}

// --- Logning og kørselsmiljø ---------------------------------------------------------------------

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-voltedge-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

// Preview-API'et er nødvendigt for at vælge environmentMode. Uden det opretter Azure et "Express"-miljø,
// som ikke understøtter hemmeligheder fra Key Vault (erfaring fra delopgave 2).
resource containerEnvironment 'Microsoft.App/managedEnvironments@2025-10-02-preview' = {
  name: 'cae-voltedge'
  location: location
  tags: tags
  properties: {
    #disable-next-line BCP037
    environmentMode: 'WorkloadProfiles'
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

resource opsActionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = if (!empty(alertEmail)) {
  name: 'ag-voltedge-drift'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'voltedge'
    enabled: true
    emailReceivers: [
      {
        name: 'Driftsansvarlig'
        emailAddress: alertEmail
        useCommonAlertSchema: true
      }
    ]
  }
}

// --- Miljøerne -----------------------------------------------------------------------------------

module staging 'modules/environment.bicep' = {
  name: 'env-staging'
  params: {
    envName: 'staging'
    location: location
    tags: tags
    postgresServerName: postgres.name
    postgresFqdn: postgres.properties.fullyQualifiedDomainName
    keyVaultName: keyVault.name
    acrName: acr.name
    acrLoginServer: acr.properties.loginServer
    containerEnvironmentId: containerEnvironment.id
    githubPrincipalId: githubIdentity.properties.principalId
    deployApp: deployApps
    containerImage: stagingImage
    minReplicas: 0 // skalerer til nul uden trafik (billigt)
    deviceApiKey: stagingDeviceApiKey
    operatorApiKey: stagingOperatorApiKey
    dbPassword: stagingDbPassword
  }
  dependsOn: [postgresFirewall]
}

module production 'modules/environment.bicep' = {
  name: 'env-production'
  params: {
    envName: 'production'
    location: location
    tags: tags
    postgresServerName: postgres.name
    postgresFqdn: postgres.properties.fullyQualifiedDomainName
    keyVaultName: keyVault.name
    acrName: acr.name
    acrLoginServer: acr.properties.loginServer
    containerEnvironmentId: containerEnvironment.id
    githubPrincipalId: githubIdentity.properties.principalId
    actionGroupId: empty(alertEmail) ? '' : opsActionGroup.id
    deployApp: deployApps
    containerImage: productionImage
    minReplicas: 1 // altid mindst én instans (oppetid)
    deviceApiKey: productionDeviceApiKey
    operatorApiKey: productionOperatorApiKey
    dbPassword: productionDbPassword
  }
  dependsOn: [postgresFirewall]
}

output acrName string = acr.name
output acrLoginServer string = acr.properties.loginServer
output keyVaultName string = keyVault.name
output postgresServerName string = postgres.name
output postgresFqdn string = postgres.properties.fullyQualifiedDomainName
output githubClientId string = githubIdentity.properties.clientId
output stagingAppName string = staging.outputs.appName
output productionAppName string = production.outputs.appName
output stagingUrl string = staging.outputs.appUrl
output productionUrl string = production.outputs.appUrl
