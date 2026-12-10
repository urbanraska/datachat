#!/usr/bin/env bash
# One-time Google Cloud setup for the CI/CD pipeline. Run in Cloud Shell. Safe to read top to bottom.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-datachat-517215}"
REGION="${REGION:-asia-south1}"
GH_REPO="${GH_REPO:-urbanraska/datachat}"      # owner/name of the GitHub repo allowed to deploy

gcloud config set project "$PROJECT_ID"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
SA_NAME="gh-deployer"
SA="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
RUNTIME_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

# 1. A place to store the Docker images
gcloud artifacts repositories describe datachat --location="$REGION" >/dev/null 2>&1 || \
  gcloud artifacts repositories create datachat --repository-format=docker --location="$REGION" \
    --description="DataChat images"

# 2. The account the pipeline acts as (can only deploy, nothing else)
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SA_NAME" --display-name="GitHub Actions deployer"
for ROLE in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser roles/secretmanager.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${SA}" --role="$ROLE" --condition=None >/dev/null
done

# 3. The running app may read the Gemini key secret
gcloud secrets add-iam-policy-binding gemini-api-key \
  --member="serviceAccount:${RUNTIME_SA}" --role="roles/secretmanager.secretAccessor" >/dev/null

# 4. Keyless login: trust GitHub's identity tokens, but only from this one repo
gcloud iam workload-identity-pools describe github --location=global >/dev/null 2>&1 || \
  gcloud iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers describe github-provider --location=global \
  --workload-identity-pool=github >/dev/null 2>&1 || \
  gcloud iam workload-identity-pools providers create-oidc github-provider --location=global \
    --workload-identity-pool=github --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
    --attribute-condition="assertion.repository=='${GH_REPO}'"
gcloud iam service-accounts add-iam-policy-binding "$SA" --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github/attribute.repository/${GH_REPO}" >/dev/null

echo
echo "Done. Add these three GitHub repository VARIABLES (Settings > Secrets and variables > Actions > Variables):"
echo "  PROJECT_NUMBER = ${PROJECT_NUMBER}"
echo "  DEPLOYER_SA    = ${SA}"
echo "  WIF_PROVIDER   = projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github/providers/github-provider"
