#!/usr/bin/env bash
# STEP 1. Create the Cloud SQL database and its secrets with Terraform. This is the step that starts costing money.
# Run in Cloud Shell, from the repository root:   bash infra/cloud/01_create.sh
# It shows the plan and asks you to type "yes" before it creates anything.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-datachat-517215}"
REGION="${REGION:-asia-south1}"
STATE_BUCKET="${STATE_BUCKET:-${PROJECT_ID}-tfstate}"

# Cloud Shell ships a stub called "terraform" that only prints install instructions, so check that it really runs,
# and if not, install the real program into your home folder (no sudo needed; it stays between sessions).
TF_VERSION="${TF_VERSION:-1.9.8}"
export PATH="$HOME/bin:$PATH"   # our own copy first, so it wins over the stub
# The stub prints text and exits with success, so "it ran" proves nothing. Only real Terraform prints "Terraform v1.x.x".
tf_ok() { terraform version 2>/dev/null | head -1 | grep -Eq '^Terraform v[0-9]+\.[0-9]+'; }
if ! tf_ok; then
  echo "Installing Terraform ${TF_VERSION} into ~/bin ..."
  mkdir -p "$HOME/bin"
  curl -fsSL -o /tmp/terraform.zip "https://releases.hashicorp.com/terraform/${TF_VERSION}/terraform_${TF_VERSION}_linux_amd64.zip"
  unzip -o -q /tmp/terraform.zip -d "$HOME/bin"
  chmod +x "$HOME/bin/terraform"
  hash -r
fi
tf_ok || { echo "Terraform still does not run. Stopping. Nothing was created."; exit 1; }
echo "Terraform ready: $(terraform version | head -1)"
gcloud config set project "$PROJECT_ID" >/dev/null

# Terraform reads the project's details through the Cloud Resource Manager API. It is free, but it is off in a new project.
echo "Making sure the free helper APIs Terraform needs are on..."
gcloud services enable cloudresourcemanager.googleapis.com serviceusage.googleapis.com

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
[ -s tfplan ] || { echo "No plan file was written, so something failed above. Stopping. Nothing was created."; exit 1; }

echo
echo "Read the plan above. It creates one Cloud SQL instance, five secret groups and a few permissions."
echo "The database bills for every hour it exists, even when nobody uses the app."
read -r -p 'Type "yes" to create it: ' ANSWER
[ "$ANSWER" = "yes" ] || { echo "Stopped. Nothing was created."; exit 0; }

terraform apply tfplan

CONN="$(terraform output -raw connection_name 2>/dev/null || true)"
[ -n "$CONN" ] || { echo "Terraform finished without a database connection name, so nothing was created. Stopping."; exit 1; }
echo
echo "Done. Add ONE more GitHub repository variable (Settings > Secrets and variables > Actions > Variables):"
echo "  SQL_CONNECTION = ${CONN}"
echo "Then run step 2:  bash infra/cloud/02_init_database.sh"
