#!/usr/bin/env bash
# TEARDOWN. Stops the costs this project adds: deletes the Cloud SQL instance, its backups and its secrets.
# Run in Cloud Shell, from the repository root:   bash infra/cloud/99_teardown.sh
#
# It does NOT delete: the budget alert (free), the Terraform state bucket (a few pennies), or the Cloud Run services
# and images from Phase 0. Cloud Run scales to zero, so an idle service costs about nothing. Add --cloud-run to delete
# those too. THIS CANNOT BE UNDONE: the shop data in Cloud SQL is gone. It can be rebuilt with steps 1 and 2.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-datachat-517215}"
REGION="${REGION:-asia-south1}"
STATE_BUCKET="${STATE_BUCKET:-${PROJECT_ID}-tfstate}"

export PATH="$HOME/bin:$PATH"
terraform version 2>/dev/null | head -1 | grep -Eq '^Terraform v[0-9]+\.[0-9]+' || { echo "Real Terraform is not installed. Run infra/cloud/01_create.sh once to install it."; exit 1; }

gcloud config set project "$PROJECT_ID" >/dev/null
read -r -p 'This deletes the database and cannot be undone. Type "delete" to continue: ' ANSWER
[ "$ANSWER" = "delete" ] || { echo "Stopped. Nothing was deleted."; exit 0; }

cd "$(dirname "$0")/../terraform"
terraform init -backend-config="bucket=${STATE_BUCKET}" -backend-config="prefix=datachat/pg"
# deletion protection must be switched off in its own step, or the destroy is refused
terraform apply -auto-approve -var="deletion_protection=false" -target=google_sql_database_instance.pg
terraform destroy -auto-approve -var="deletion_protection=false"

if [ "${1:-}" = "--cloud-run" ]; then
  gcloud run services delete datachat-api --region "$REGION" --quiet || true
  gcloud run services delete datachat-web --region "$REGION" --quiet || true
fi

echo
echo "Deleted. Check Cloud console > Billing > Reports tomorrow to confirm the daily cost has dropped."
echo "The live site still opens, but the coffee shop mode will say the database is unreachable."
