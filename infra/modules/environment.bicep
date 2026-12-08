// Ét miljø (staging eller production): database, hemmeligheder, identitet, Container App og alarmer.
// Kaldes to gange fra main.bicep. Hvert miljø har sine egne nøgler og sin egen databaserolle, og
// miljøets identitet kan kun læse sine egne hemmeligheder (least privilege, "aldrig del nøgler på tværs").

@allowed(['staging', 'production'])
param envName string
param location string
param tags object
param postgresServerName string
param postgresFqdn string
param keyVaultName string
param acrName string
param acrLoginServer string
param containerEnvironmentId string
param githubPrincipalId string
param actionGroupId string = ''
param deployApp bool = false
param containerImage string = ''
@minValue(0)
param minReplicas int = 0

@secure()
param deviceApiKey string
@secure()
param operatorApiKey string
@secure()
@description('Adgangskode til miljøets egen databaserolle (voltedge_<miljø>), oprettet af deploy.ps1')
param dbPassword string

var short = envName == 'production' ? 'prod' : 'staging'
var dbName = 'voltedge_${envName}'
var dbRole = 'voltedge_${envName}'
var appName = 'ca-voltedge-${short}'
var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6' // gitleaks:allow
  contributor: 'b24988ac-6180-42a0-ab88-20f7382dd24c'
}

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = {
  name: postgresServerName
}

resource database 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: dbName
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: acrName
}

// --- Identitet: kun dette miljø ------------------------------------------------------

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-voltedge-${short}'
  location: location
  tags: tags
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, identity.id, roles.acrPull)
  scope: acr
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}

// --- Hemmeligheder (én pr. miljø) og adgang til netop dem ----------------------------------

resource deviceKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: '${envName}-device-api-key'
  properties: { value: deviceApiKey }
}

resource operatorKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: '${envName}-operator-api-key'
  properties: { value: operatorApiKey }
}

resource dbPasswordSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: '${envName}-db-password'
  properties: { value: dbPassword }
}

resource databaseUrlSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: '${envName}-database-url'
  properties: {
    value: 'postgresql+psycopg://${dbRole}:${dbPassword}@${postgresFqdn}:5432/${dbName}?sslmode=require'
  }
}

// Rollen gives på den enkelte hemmelighed, ikke på hele vaulten: staging kan ikke læse production
resource readDeviceKey 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(deviceKeySecret.id, identity.id, roles.keyVaultSecretsUser)
  scope: deviceKeySecret
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

resource readOperatorKey 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(operatorKeySecret.id, identity.id, roles.keyVaultSecretsUser)
  scope: operatorKeySecret
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

resource readDatabaseUrl 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(databaseUrlSecret.id, identity.id, roles.keyVaultSecretsUser)
  scope: databaseUrlSecret
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

// --- Container App -------------------------------------------------------------------------

resource app 'Microsoft.App/containerApps@2024-03-01' = if (deployApp) {
  name: appName
  location: location
  tags: union(tags, { environment: envName })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: containerEnvironmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false // kun HTTPS
      }
      registries: [
        {
          server: acrLoginServer
          identity: identity.id
        }
      ]
      // Hemmelighederne hentes fra Key Vault ved opstart. De står aldrig i koden eller pipelinen
      secrets: [
        { name: 'device-api-key', keyVaultUrl: deviceKeySecret.properties.secretUri, identity: identity.id }
        { name: 'operator-api-key', keyVaultUrl: operatorKeySecret.properties.secretUri, identity: identity.id }
        { name: 'database-url', keyVaultUrl: databaseUrlSecret.properties.secretUri, identity: identity.id }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: containerImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: [
            { name: 'ENVIRONMENT', value: envName }
            { name: 'DEVICE_API_KEY', secretRef: 'device-api-key' }
            { name: 'OPERATOR_API_KEY', secretRef: 'operator-api-key' }
            { name: 'DATABASE_URL', secretRef: 'database-url' }
            { name: 'LOG_LEVEL', value: 'INFO' }
            { name: 'RATE_LIMIT_PER_MINUTE', value: '300' }
            { name: 'WEATHER_API_ENABLED', value: 'true' }
            { name: 'SEED_DEMO_DATA', value: 'true' } // kun i en tom database
          ]
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: '/health', port: 8000 }
              initialDelaySeconds: 15
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: { path: '/health', port: 8000 }
              initialDelaySeconds: 10
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: 2
        rules: [
          {
            name: 'http-load'
            http: { metadata: { concurrentRequests: '50' } }
          }
        ]
      }
    }
  }
  dependsOn: [
    acrPull
    readDeviceKey
    readOperatorKey
    readDatabaseUrl
    database
  ]
}

// Least privilege: GitHub må kun opdatere selve app'en, ikke database eller Key Vault
resource githubContributorOnApp 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployApp) {
  name: guid(resourceGroup().id, appName, githubPrincipalId, roles.contributor)
  scope: app
  properties: {
    principalId: githubPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.contributor)
  }
}

// --- Alarmer: serverfejl og genstarter (kun production sender e-mail) ------------------------

var alertActions = empty(actionGroupId) ? [] : [{ actionGroupId: actionGroupId }]

resource serverErrorAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = if (deployApp) {
  name: 'alert-voltedge-${short}-serverfejl'
  location: 'global'
  tags: tags
  properties: {
    description: 'API\'et har svaret med HTTP 5xx. Find fejlen i Log Analytics via request_id.'
    severity: envName == 'production' ? 1 : 3
    enabled: true
    scopes: [app.id]
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    autoMitigate: true
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'Serverfejl'
          metricNamespace: 'Microsoft.App/containerApps'
          metricName: 'Requests'
          dimensions: [{ name: 'statusCodeCategory', operator: 'Include', values: ['5xx'] }]
          operator: 'GreaterThan'
          threshold: 0
          timeAggregation: 'Total'
        }
      ]
    }
    actions: envName == 'production' ? alertActions : []
  }
}

resource restartAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = if (deployApp) {
  name: 'alert-voltedge-${short}-genstarter'
  location: 'global'
  tags: tags
  properties: {
    description: 'Containeren er genstartet flere gange. Tjek /health og databaseforbindelsen.'
    severity: 2
    enabled: true
    scopes: [app.id]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    autoMitigate: true
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'Genstarter'
          metricNamespace: 'Microsoft.App/containerApps'
          metricName: 'RestartCount'
          operator: 'GreaterThan'
          threshold: 2
          timeAggregation: 'Total'
        }
      ]
    }
    actions: envName == 'production' ? alertActions : []
  }
}

output appName string = appName
output appUrl string = deployApp ? 'https://${app!.properties.configuration.ingress.fqdn}' : ''
output dbName string = dbName
output dbRole string = dbRole
