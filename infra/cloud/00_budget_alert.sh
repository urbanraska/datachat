#!/usr/bin/env bash
# STEP 0. Run this BEFORE anything else. It creates a budget alert, so Google emails you as spending grows.
# Nothing is created that costs money. Run it in Cloud Shell. Only you can run it: it needs billing permission.
#
#   BILLING_ACCOUNT=XXXXXX-XXXXXX-XXXXXX bash infra/cloud/00_budget_alert.sh
#
# Find your billing account id with:  gcloud billing accounts list
#
# Important: a budget ALERT only emails you. It does not stop spending. The teardown script (99_teardown.sh) does.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-datachat-517215}"
AMOUNT="${AMOUNT:-1800}"                      # in the currency of your billing account (you chose INR 1800)
: "${BILLING_ACCOUNT:?Set BILLING_ACCOUNT first. Run: gcloud billing accounts list}"

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
echo "Creating a budget of ${AMOUNT} per month for project ${PROJECT_ID} on billing account ${BILLING_ACCOUNT}"

# The amount has no currency code on purpose: Google then uses your billing account's own currency.
if ! gcloud billing budgets create \
    --billing-account="$BILLING_ACCOUNT" \
    --display-name="DataChat monthly" \
    --budget-amount="$AMOUNT" \
    --filter-projects="projects/${PROJECT_NUMBER}" \
    --threshold-rule=percent=0.5 \
    --threshold-rule=percent=0.9 \
    --threshold-rule=percent=1.0 \
    --threshold-rule=percent=1.0,basis=forecasted-spend; then
  echo
  echo "The budget was not created. Do NOT continue to step 1 until it exists."
  echo "You can also create it by hand: Cloud console > Billing > Budgets & alerts > Create budget."
  exit 1
fi

echo
echo "Budget created. You now get emails at 50%, 90% and 100% of ${AMOUNT}, and when the forecast reaches 100%."
echo "Check it: Cloud console > Billing > Budgets & alerts. Then run step 1."
