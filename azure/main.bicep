@description('Azure region for all resources')
param location string = resourceGroup().location

@description('Prefix for resource names')
param namePrefix string = 'jobhunter'

@secure()
@description('DeepSeek API key stored in Key Vault')
param deepseekApiKey string

param deepseekBaseUrl string = 'https://api.deepseek.com'
param model string = 'deepseek-chat'

@secure()
@description('Shared secret required by UI/WebSocket endpoints; also embedded in the web runtime config')
param uiToken string

@description('Entra ID UPN allowed to use the app (used when authMode=entra)')
param allowedUser string = ''
param authMode string = 'entra'

@description('Container image for the FastAPI API, e.g. myacr.azurecr.io/jobhunter-api:latest')
param apiImage string

@description('Container image for the Next.js web UI, e.g. myacr.azurecr.io/jobhunter-web:latest')
param webImage string

@secure()
param postgresAdminPassword string

param postgresAdminLogin string = 'jobhunteradmin'
param containerCpu string = '0.5'
param containerMemory string = '1Gi'

var suffix = uniqueString(resourceGroup().id)
var acrName = '${replace(namePrefix, '-', '')}${suffix}'
var pgName = '${namePrefix}-pg-${suffix}'
var storageName = '${replace(namePrefix, '-', '')}${suffix}'
var kvName = '${namePrefix}-kv-${suffix}'
var identityName = '${namePrefix}-id-${suffix}'
var envName = '${namePrefix}-env'
var apiName = '${namePrefix}-api'
var webName = '${namePrefix}-web'
var lawName = '${namePrefix}-logs'
var kvSecretsUserRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: acrName
  location: location
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: true }
}

resource law 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: lawName
  location: location
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: 30 }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityName
  location: location
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource resumeContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: 'jobhunter-resumes'
  properties: { publicAccess: 'None' }
}

resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2023-12-01-preview' = {
  name: pgName
  location: location
  sku: { name: 'Standard_B1ms', tier: 'Burstable' }
  properties: {
    version: '16'
    administratorLogin: postgresAdminLogin
    administratorLoginPassword: postgresAdminPassword
    storage: { storageSizeGB: 32 }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    network: { publicNetworkAccess: 'Enabled' }
    highAvailability: { mode: 'Disabled' }
  }
}

resource pgFirewall 'Microsoft.DBforPostgreSQL/flexibleServers/firewalls@2023-12-01-preview' = {
  parent: pg
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

resource pgDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2023-12-01-preview' = {
  parent: pg
  name: 'jobhunter'
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: kvName
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

resource deepseekSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'deepseek-api-key'
  properties: { value: deepseekApiKey }
}

resource uiTokenSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'ui-token'
  properties: { value: uiToken }
}

resource kvRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, identity.id, kvSecretsUserRole)
  scope: keyVault
  properties: {
    roleDefinitionId: kvSecretsUserRole
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource containerEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: envName
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: law.properties.customerId
        sharedKey: law.listKeys().primarySharedKey
      }
    }
  }
}

var storageConnectionString = 'DefaultEndpointsProtocol=https;AccountName=${storage.name};AccountKey=${storage.listKeys().keys[0].value};EndpointSuffix=${environment().suffixes.storage}'
var acrUsername = acr.listCredentials().username
var acrPassword = acr.listCredentials().passwords[0].value
var dbUrl = 'postgresql+psycopg://${postgresAdminLogin}:${postgresAdminPassword}@${pgName}.postgres.database.azure.com:5432/jobhunter?sslmode=require'

resource apiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: apiName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: containerEnv.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000, transport: 'auto', allowInsecure: false }
      secrets: [
        { name: 'registry-password', value: acrPassword }
        { name: 'pg-password', value: postgresAdminPassword }
        { name: 'deepseek-api-key', keyVaultUrl: 'https://${kvName}.vault.azure.net/secrets/deepseek-api-key', identity: identity.id }
        { name: 'ui-token', keyVaultUrl: 'https://${kvName}.vault.azure.net/secrets/ui-token', identity: identity.id }
        { name: 'storage-connection', value: storageConnectionString }
      ]
      registries: [
        { server: '${acrName}.azurecr.io', username: acrUsername, passwordSecretRef: 'registry-password' }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: apiImage
          resources: { cpu: json(containerCpu), memory: containerMemory }
          env: [
            { name: 'JOBHUNTER_DB_URL', value: dbUrl }
            { name: 'JOBHUNTER_STORAGE_DIR', value: '/tmp/jobhunter-storage' }
            { name: 'AZURE_STORAGE_CONNECTION_STRING', secretRef: 'storage-connection' }
            { name: 'JOBHUNTER_BLOB_CONTAINER', value: 'jobhunter-resumes' }
            { name: 'DEEPSEEK_API_KEY', secretRef: 'deepseek-api-key' }
            { name: 'DEEPSEEK_BASE_URL', value: deepseekBaseUrl }
            { name: 'JOBHUNTER_MODEL', value: model }
            { name: 'JOBHUNTER_AUTH_MODE', value: authMode }
            { name: 'JOBHUNTER_ALLOWED_USER', value: allowedUser }
            { name: 'JOBHUNTER_UI_TOKEN', secretRef: 'ui-token' }
            { name: 'JOBHUNTER_CORS_ORIGINS', value: '*' }
          ]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 1 }
    }
  }
}

resource webApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: webName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: containerEnv.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 3000, transport: 'auto', allowInsecure: false }
      secrets: [
        { name: 'registry-password', value: acrPassword }
        { name: 'ui-token', keyVaultUrl: 'https://${kvName}.vault.azure.net/secrets/ui-token', identity: identity.id }
      ]
      registries: [
        { server: '${acrName}.azurecr.io', username: acrUsername, passwordSecretRef: 'registry-password' }
      ]
    }
    template: {
      containers: [
        {
          name: 'web'
          image: webImage
          resources: { cpu: json(containerCpu), memory: containerMemory }
          env: [
            { name: 'JOBHUNTER_API_BASE', value: 'https://${apiApp.properties.configuration.ingress.fqdn}' }
            { name: 'JOBHUNTER_UI_TOKEN', secretRef: 'ui-token' }
          ]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 1 }
    }
  }
}

output apiUrl string = 'https://${apiApp.properties.configuration.ingress.fqdn}'
output webUrl string = 'https://${webApp.properties.configuration.ingress.fqdn}'
output acrLoginServer string = acr.properties.loginServer
output keyVaultName string = keyVault.name
