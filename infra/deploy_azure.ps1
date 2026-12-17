$ErrorActionPreference = "Stop"
$RG = "Azure"
$CAE = "cae-smarthosp-sh23"
$ACR = "acrsmarthospsh23.azurecr.io"
$IMAGE = "$ACR/smart-hospital:v2"
$KV = "kv-smarthosp-sh23"
$ID_RES = az identity show -g $RG -n id-smarthosp-sh23 --query id -o tsv
$APPI_CS = az monitor app-insights component show -g $RG -a appi-smarthosp-sh23 --query connectionString -o tsv
$AOAI_EP = az cognitiveservices account show -g $RG -n aoai-smarthosp-sh23 --query properties.endpoint -o tsv
$AOAI_KEY = az cognitiveservices account keys list -g $RG -n aoai-smarthosp-sh23 --query key1 -o tsv

# Read JWT_SECRET from environment or Key Vault (never hardcode secrets in Git)
$JWT_SEC = $env:JWT_SECRET
if (-not $JWT_SEC) {
  $JWT_SEC = az keyvault secret show --vault-name $KV --name jwt-secret --query value -o tsv 2>$null
}
if (-not $JWT_SEC -or $JWT_SEC.Length -lt 32) {
  throw "JWT_SECRET must be provided via `$env:JWT_SECRET or Key Vault '$KV/jwt-secret' (>= 32 chars)."
}

$services = @(
  @{ name="identity-service"; mod="services.identity.app.main:app"; port=8001 },
  @{ name="patient-service"; mod="services.patient.app.main:app"; port=8002 },
  @{ name="doctor-staff-service"; mod="services.doctor_staff.app.main:app"; port=8003 },
  @{ name="appointment-service"; mod="services.appointment.app.main:app"; port=8004 },
  @{ name="emr-service"; mod="services.emr.app.main:app"; port=8005 },
  @{ name="lab-service"; mod="services.lab.app.main:app"; port=8006 },
  @{ name="pharmacy-service"; mod="services.pharmacy.app.main:app"; port=8007 },
  @{ name="billing-service"; mod="services.billing.app.main:app"; port=8008 },
  @{ name="bed-ward-service"; mod="services.bed_ward.app.main:app"; port=8009 },
  @{ name="notification-service"; mod="services.notification.app.main:app"; port=8010 },
  @{ name="orchestrator-agent"; mod="agents.orchestrator.app.main:app"; port=8020 }
)

foreach ($s in $services) {
  Write-Host "Deploying $($s.name)..."
  az containerapp create -g $RG -n $s.name --environment $CAE `
    --image $IMAGE --registry-server $ACR --registry-identity $ID_RES --user-assigned $ID_RES `
    --ingress internal --target-port $s.port --min-replicas 1 --max-replicas 3 `
    --secrets "appinsights-cs=$APPI_CS" "aoai-key=$AOAI_KEY" "jwt-sec=$JWT_SEC" `
    --env-vars "SERVICE_NAME=$($s.name)" "SERVICE_MODULE=$($s.mod)" "PORT=$($s.port)" `
      "JWT_SECRET=secretref:jwt-sec" "DOCTOR_URL=http://doctor-staff-service" "APPOINTMENT_URL=http://appointment-service" `
      "APPLICATIONINSIGHTS_CONNECTION_STRING=secretref:appinsights-cs" `
      "AOAI_ENDPOINT=$AOAI_EP" "AOAI_API_KEY=secretref:aoai-key" "CHAT_DEPLOYMENT=gpt-5-nano" `
    -o none
}

Write-Host "Deploying api-gateway (external ingress)..."
az containerapp create -g $RG -n api-gateway --environment $CAE `
  --image $IMAGE --registry-server $ACR --registry-identity $ID_RES --user-assigned $ID_RES `
  --ingress external --target-port 8000 --min-replicas 1 --max-replicas 3 `
  --scale-rule-name http-concurrency --scale-rule-type http --scale-rule-metadata concurrentRequests=20 `
  --secrets "appinsights-cs=$APPI_CS" "jwt-sec=$JWT_SEC" `
  --env-vars "SERVICE_NAME=api-gateway" "SERVICE_MODULE=gateway.app.main:app" "PORT=8000" `
    "JWT_SECRET=secretref:jwt-sec" `
    "APPLICATIONINSIGHTS_CONNECTION_STRING=secretref:appinsights-cs" `
    "IDENTITY_URL=http://identity-service" "PATIENT_URL=http://patient-service" `
    "DOCTOR_URL=http://doctor-staff-service" "APPOINTMENT_URL=http://appointment-service" `
    "EMR_URL=http://emr-service" "LAB_URL=http://lab-service" `
    "PHARMACY_URL=http://pharmacy-service" "BILLING_URL=http://billing-service" `
    "BED_URL=http://bed-ward-service" "NOTIFICATION_URL=http://notification-service" `
    "ORCHESTRATOR_URL=http://orchestrator-agent" `
  --query "properties.configuration.ingress.fqdn" -o tsv
