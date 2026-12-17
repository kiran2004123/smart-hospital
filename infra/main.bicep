param location string = resourceGroup().location
param suffix string = uniqueString(resourceGroup().id)

resource law 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: 'law-smarthosp-${suffix}'
  location: location
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: 30 }
}

resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-smarthosp-${suffix}'
  location: location
  kind: 'web'
  properties: { Application_Type: 'web', WorkspaceResourceId: law.id }
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acrsmarthosp${suffix}'
  location: location
  sku: { name: 'Basic' }
}

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-smarthosp-${suffix}'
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

resource sb 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' = {
  name: 'sb-smarthosp-${suffix}'
  location: location
  sku: { name: 'Standard', tier: 'Standard' }
}

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-smarthosp-${suffix}'
  location: location
  properties: {
    sku: { family: 'A', name: 'standard' }
    tenantId: subscription().tenantId
    enableRbacAuthorization: true
  }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-smarthosp-${suffix}'
  location: location
}

output acrLoginServer string = acr.properties.loginServer
output containerAppsEnvId string = cae.id
output appInsightsConnectionString string = appi.properties.ConnectionString
