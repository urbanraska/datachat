#!/usr/bin/env bash
# STEP 1. Create the Cloud SQL database and its secrets with Terraform. This is the step that starts costing money.
# Run in Cloud Shell, from the repository root:   bash infra/cloud/01_create.sh
# It shows the plan and asks you to type "yes" before it creates anything.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-datachat-517215}"
REGION="${REGION:-asia-south1}"
STATE_BUCKET="${STATE_BUCKET:-${PROJECT_ID}-tfstate}"

command -v terraform >/dev/null || { echo "terraform not found. Cloud Shell has it; on your own computer install it first."; exit 1; }
gcloud config set project "$PROJECT_ID" >/dev/null

echo "Checking that the budget alert from step 0 exists..."
BILLING_ACCOUNT="$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingAccountName)' | sed 's#billingAccounts/##')"
if [ -z "$BILLING_ACCOUNT" ] || ! gcloud billing budgets list --billing-account="$BILLING_ACCOUNT" --format='value(displayName)' 2>/dev/null | grep -q "DataChat monthly"; then
  echo "No budget called 'DataChat monthly' was found. Run infra/cloud/00_budget_alert.sh first."
  exit 1
fi
echo "Budget found."

# A private, versioned bucket for the Terraform state (the state holds the generated passwords).
if ! gcloud storage buckets describe "gs://${STATE_BUCKET}" >/dev/null 2>&1; then
  echo "Creating state bucket gs://${STATE_BUCKET}"
  gcloud storage buckets create "gs://${STATE_BUCKET}" --location="$REGION" --uniform-bucket-level-access --public-access-prevention
  gcloud storage buckets update "gs://${STATE_BUCKET}" --versioning
fi

cd "$(dirname "$0")/../terraform"
terraform init -backend-config="bucket=${STATE_BUCKET}" -backend-config="prefix=datachat/pg"
terraform plan -out=tfplan

echo
echo "Read the plan above. It creates one Cloud SQL instance, five secret groups and a few permissions."
echo "The database bills for every hour it exists, even when nobody uses the app."
read -r -p 'Type "yes" to create it: ' ANSWER
[ "$ANSWER" = "yes" ] || { echo "Stopped. Nothing was created."; exit 0; }

terraform apply tfplan

CONN="$(terraform output -raw connection_name)"
echo
echo "Done. Add ONE more GitHub repository variable (Settings > Secrets and variables > Actions > Variables):"
echo "  SQL_CONNECTION = ${CONN}"
echo "Then run step 2:  bash infra/cloud/02_init_database.sh"
