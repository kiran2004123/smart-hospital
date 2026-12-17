# Live Azure Deployment Proof (Captured 2026-12-17T11:05:04Z)

- **GitHub Repository:** https://github.com/kiran2004123/smart-hospital
- **Public API Gateway & Demo UI:** `https://api-gateway.grayriver-42286274.eastus.azurecontainerapps.io`

## 1. Deployed Azure Foundation (`Azure` Resource Group)
```text
Name                                     Location
---------------------------------------  ----------
law-smarthosp-sh23                       eastus
id-smarthosp-sh23                        eastus
kv-smarthosp-sh23                        eastus
acrsmarthospsh23                         eastus
appi-smarthosp-sh23                      eastus
cae-smarthosp-sh23                       eastus
aoai-smarthosp-sh23                      eastus
Failure Anomalies - appi-smarthosp-sh23  global
ag-smarthosp-sh23                        global
alert-restarts-sh23                      global
alert-cpu-sh23                           global
alert-memory-sh23                        global
```

## 2. Deployed Azure Container Apps (`cae-smarthosp-sh23`)
```text
Name                  Fqdn                                                                           MinReplicas    MaxReplicas    State
--------------------  -----------------------------------------------------------------------------  -------------  -------------  ---------
identity-service      identity-service.internal.grayriver-42286274.eastus.azurecontainerapps.io      1              3              Succeeded
patient-service       patient-service.internal.grayriver-42286274.eastus.azurecontainerapps.io       1              3              Succeeded
doctor-staff-service  doctor-staff-service.internal.grayriver-42286274.eastus.azurecontainerapps.io  1              3              Succeeded
appointment-service   appointment-service.internal.grayriver-42286274.eastus.azurecontainerapps.io   1              3              Succeeded
emr-service           emr-service.internal.grayriver-42286274.eastus.azurecontainerapps.io           1              3              Succeeded
lab-service           lab-service.internal.grayriver-42286274.eastus.azurecontainerapps.io           1              3              Succeeded
pharmacy-service      pharmacy-service.internal.grayriver-42286274.eastus.azurecontainerapps.io      1              3              Succeeded
api-gateway           api-gateway.grayriver-42286274.eastus.azurecontainerapps.io                    1              3              Succeeded
orchestrator-agent    orchestrator-agent.internal.grayriver-42286274.eastus.azurecontainerapps.io    1              3              Succeeded
notification-service  notification-service.internal.grayriver-42286274.eastus.azurecontainerapps.io  1              3              Succeeded
billing-service       billing-service.internal.grayriver-42286274.eastus.azurecontainerapps.io       1              3              Succeeded
bed-ward-service      bed-ward-service.internal.grayriver-42286274.eastus.azurecontainerapps.io      1              3              Succeeded
```

## 3. Azure Container Registry Build Runs (`acrsmarthospsh23`)
```text
RUN ID    TASK    PLATFORM    STATUS     TRIGGER    STARTED               DURATION
--------  ------  ----------  ---------  ---------  --------------------  ----------
ca2               linux       Succeeded  Manual     2026-12-17T10:26:39Z  00:01:15
ca1               linux       Succeeded  Manual     2026-12-17T09:32:27Z  00:01:17
```

## 4. Azure Monitor Alert Rules (Action Group: `ag-smarthosp-sh23`)
```text
Name                 Enabled    Severity    Window    Freq
-------------------  ---------  ----------  --------  ------
alert-restarts-sh23  True       2           PT15M     PT5M
alert-cpu-sh23       True       2           PT5M      PT1M
alert-memory-sh23    True       2           PT5M      PT1M
```
