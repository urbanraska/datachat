#!/usr/bin/env bash
# STEP 2. One-time: create the three roles and two databases, then load the coffee shop's data.
# Run in Cloud Shell, from the repository root, after step 1:   bash infra/cloud/02_init_database.sh
# It reaches the database through the Cloud SQL Auth Proxy: an encrypted tunnel that checks your Google login.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-datachat-517215}"
INSTANCE="${INSTANCE:-datachat-pg}"
PORT="${PORT:-5433}"
PROXY_VERSION="${PROXY_VERSION:-v2.28.1}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

gcloud config set project "$PROJECT_ID" >/dev/null
CONN="$(gcloud sql instances describe "$INSTANCE" --format='value(connectionName)')"
secret() { gcloud secrets versions access latest --secret="$1"; }

# 1. The proxy program
if [ ! -x /tmp/cloud-sql-proxy ]; then
  curl -fsSL -o /tmp/cloud-sql-proxy "https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/${PROXY_VERSION}/cloud-sql-proxy.linux.amd64"
  chmod +x /tmp/cloud-sql-proxy
fi
/tmp/cloud-sql-proxy --port "$PORT" "$CONN" >/tmp/proxy.log 2>&1 &
PROXY_PID=$!
trap 'kill $PROXY_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 20); do (echo > "/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null && break; sleep 1; done
(echo > "/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null || { echo "The proxy did not start. See /tmp/proxy.log"; exit 1; }
echo "Proxy is up on 127.0.0.1:${PORT}"

# 2. Roles and databases (plain SQL, as the admin user; passwords come from Secret Manager)
export PGPASSWORD="$(secret datachat-pg-admin-password)"
psql "host=127.0.0.1 port=${PORT} user=postgres dbname=postgres sslmode=disable" \
  -v owner_pw="$(secret datachat-pg-owner-password)" \
  -v ro_pw="$(secret datachat-pg-ro-password)" \
  -v app_pw="$(secret datachat-pg-app-password)" \
  -f "$ROOT/infra/cloud/init_roles.sql"
unset PGPASSWORD

# 3. The shop's data: the same seeder you ran on your laptop, as the owner role (it also grants the read-only role its columns)
cd "$ROOT/backend"
python3 -m pip install --quiet --user -r requirements.txt
OWNER_PW="$(secret datachat-pg-owner-password)"
DATACHAT_PG_COFFEE_OWNER_DSN="postgresql://datachat_owner:${OWNER_PW}@127.0.0.1:${PORT}/coffee?sslmode=disable" \
  python3 -m app.coffee_pg seed

echo
echo "Database is ready. Push to main (or run the Deploy workflow) so the API picks up the new settings."
