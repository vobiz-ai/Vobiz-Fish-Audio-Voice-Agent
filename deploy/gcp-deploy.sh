#!/usr/bin/env bash
# Deploy the app on a Compute Engine VM in Mumbai (asia-south1), next to Vobiz's media.
#   gcloud auth login
#   PROJECT=integrations-510010 bash deploy/gcp-deploy.sh
# Needs a filled .env (keys, STREAM_SECRET) in the repo root. PUBLIC_HOSTNAME is set here from the VM's
# static IP using sslip.io (a hostname that resolves to the IP), so no DNS change is needed.
set -euo pipefail
PROJECT=${PROJECT:?set PROJECT}
REGION=asia-south1; ZONE=asia-south1-a; VM=vobiz-fish-agent; IP_NAME=vobiz-fish-agent-ip
gcloud config set project "$PROJECT" >/dev/null

gcloud services enable compute.googleapis.com
gcloud compute addresses describe "$IP_NAME" --region "$REGION" >/dev/null 2>&1 || \
  gcloud compute addresses create "$IP_NAME" --region "$REGION"
IP=$(gcloud compute addresses describe "$IP_NAME" --region "$REGION" --format='value(address)')
HOST="${IP//./-}.sslip.io"; echo "static IP $IP -> https://$HOST"

gcloud compute firewall-rules describe allow-web-vobiz-fish >/dev/null 2>&1 || \
  gcloud compute firewall-rules create allow-web-vobiz-fish --allow tcp:80,tcp:443 --target-tags vobiz-fish-agent

gcloud compute instances describe "$VM" --zone "$ZONE" >/dev/null 2>&1 || \
  gcloud compute instances create "$VM" --zone "$ZONE" --machine-type e2-small --address "$IP_NAME" \
    --image-family debian-12 --image-project debian-cloud --tags vobiz-fish-agent \


SSH=(--zone "$ZONE" --project "$PROJECT" --quiet --strict-host-key-checking=no)
echo "waiting for the VM to accept ssh..."
for i in $(seq 1 30); do gcloud compute ssh "$VM" "${SSH[@]}" --command 'true' >/dev/null 2>&1 && break; sleep 10; done
gcloud compute ssh "$VM" "${SSH[@]}" --command 'command -v docker >/dev/null || (curl -fsSL https://get.docker.com | sudo sh); sudo docker compose version'

# Send the source and the .env (never committed) to the VM.
TMP=$(mktemp -d); git ls-files | tar -czf "$TMP/src.tgz" -T -
grep -v '^PUBLIC_HOSTNAME=' .env > "$TMP/.env"; echo "PUBLIC_HOSTNAME=$HOST" >> "$TMP/.env"
gcloud compute scp "$TMP/src.tgz" "$TMP/.env" "$VM": "${SSH[@]}"
gcloud compute ssh "$VM" --zone "$ZONE" --command \
  'mkdir -p app && tar -xzf src.tgz -C app && mv .env app/.env && chmod 600 app/.env && cd app && sudo docker compose -f deploy/docker-compose.yml --env-file .env up -d --build'

echo "deployed. Check: curl https://$HOST/health"
echo "Then point the Vobiz Voice Application answer/hangup URLs at https://$HOST/answer and /hangup."
