# ADR 0003: Cloud SQL for PostgreSQL, created with Terraform (Phase 3a)

Status: accepted. Date: December 2026.

## Context
The live demo still runs the SQLite shop. The Postgres version (read-only role, column grants, pgvector, reviewer) only runs on a laptop. A recruiter cannot open a laptop. The goal is a live link to the Postgres version, with a hard cost limit and a way to delete everything.

## Decisions

| Choice | Why this | Why not the alternative |
|---|---|---|
| Cloud SQL for PostgreSQL 16, smallest shared-core size | Managed backups and patches; supports the pgvector extension; same major version as local | A VM with Postgres: more to secure and patch. AlloyDB: much dearer for a demo |
| Same region as Cloud Run (asia-south1) | Faster queries, no cross-region traffic | A cheaper region: slower and may add network cost |
| Connect through the Cloud SQL socket on Cloud Run, no authorized networks | The database accepts no direct internet connection; access is checked against IAM | Opening a public IP range: weaker |
| Roles created with plain SQL, not Terraform | Users made by Terraform join the cloudsqlsuperuser group. The read-only role must have no such power | Terraform users: simpler, but would break the "read-only in three ways" design |
| Generated passwords in Secret Manager; owner password never given to the running API | The API can read and query but cannot create tables | One shared password in an environment variable |
| Remote Terraform state in a private, versioned bucket | The state file holds the generated passwords, so it must not sit in git or on a laptop | Local state: easy to lose or leak |
| Disk auto-grow off, one zone, no point-in-time recovery | Each of these removes a way for the bill to grow by itself | Defaults: safer for data, dearer |
| Budget alert is step 0; the creation script refuses to run without it | Spending must be visible before it starts | Adding it later |
| Deploy workflow adds the Cloud SQL flags only when `SQL_CONNECTION` is set | Existing deploys keep working until the database exists | Always require it |

## What a budget alert does not do
It emails the owner. It does not stop spending. Only the teardown script stops the cost.

## Run live (17 to 19 December 2026)
Run by the owner in Cloud Shell:
- `00_budget_alert.sh`: the budget was created. The `--filter-projects` flag is accepted.
- `01_create.sh`: `terraform plan` and `apply` created all 23 resources. Cloud SQL accepted PostgreSQL 16, the smallest shared-core size, in asia-south1. The instance took 8 minutes 38 seconds.
- `02_init_database.sh`: the Auth Proxy download worked, Cloud SQL accepted every statement in `init_roles.sql`, and the seeder loaded all 13 tables.
- The Deploy workflow: its last step reached the database through the Cloud SQL socket and listed `cafe_sales` with 16,381 rows.

## Found on the first real run
- Cloud Shell has a fake `terraform` command that prints install instructions and exits with success. A check that only asks "does it run" passes on it. The script now accepts only output that starts with `Terraform v` and installs version 1.9.8 into `~/bin` otherwise.
- Terraform needs the Cloud Resource Manager API, which is off in a new project. The script now enables it and the Service Usage API first.

## Not yet confirmed
- The monthly price of this instance size for PostgreSQL in this region. Check Billing, then Reports, after a day.
- The three live questions in the browser (revenue, the private column, the delete request). The database connection itself is confirmed.

## Tested before the live run
- `init_roles.sql` runs twice without error on PostgreSQL 16 and leaves three roles with no superuser, create-database or create-role rights.
- The coffee seeder, the 41 Postgres tests and the read-only role's refusals pass against a database built only from that script, through a socket-style connection string like the one Cloud Run uses.

## Consequences
- The database bills for every hour it exists. The teardown script deletes it, its backups and its secrets, and the data with them.
- The API opens one database connection per query. There is no pool yet, so connections are limited on the smallest size.
- Sessions still live in SQLite on the Cloud Run instance and reset when it recycles.
