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

## Not tested here
My workspace cannot reach Google Cloud or download Terraform. These pieces were read and parsed but never run:

- `terraform validate`, `plan` and `apply`.
- The `gcloud billing budgets create` flags (`--filter-projects` in particular).
- The Cloud SQL Auth Proxy download link for the Linux build.
- Whether Cloud SQL accepts the exact statements in `init_roles.sql` (it was tested on plain PostgreSQL 16, not on Cloud SQL).
- Whether the smallest shared-core size is offered for PostgreSQL 16 in this region, and its PostgreSQL price.

The first real run is the lab, in the owner's Cloud Shell. Any error there is a finding, not a failure to hide.

## Tested here
- `init_roles.sql` runs twice without error on PostgreSQL 16 and leaves three roles with no superuser, create-database or create-role rights.
- The coffee seeder, the 41 Postgres tests and the read-only role's refusals pass against a database built only from that script, through a socket-style connection string like the one Cloud Run will use.

## Consequences
- The database bills for every hour it exists. The teardown script deletes it, its backups and its secrets, and the data with them.
- The API opens one database connection per query. There is no pool yet, so connections are limited on the smallest size.
- Sessions still live in SQLite on the Cloud Run instance and reset when it recycles.
