-- Runs ONCE, the first time the Postgres container starts with an empty data volume.
-- DEV ONLY passwords. In production every secret comes from Secret Manager and these roles are created by Terraform.
-- POSTGRES_DB=coffee (set in docker-compose.yml) is the shop's database; the app keeps its own vectors in datachat_app.

CREATE ROLE datachat_owner LOGIN PASSWORD 'datachat_owner_dev';   -- creates tables, loads data (seeding only)
CREATE ROLE datachat_ro    LOGIN PASSWORD 'datachat_ro_dev';      -- what the API uses to run the model's SQL: SELECT only
CREATE ROLE datachat_app   LOGIN PASSWORD 'datachat_app_dev';     -- the API's own metadata database (vector index)

-- The read-only role is read-only in three independent ways: no write privileges (granted at seed time),
-- read-only transactions by default, and a server-side time limit. It can neither create objects nor change settings.
ALTER ROLE datachat_ro SET default_transaction_read_only = on;
ALTER ROLE datachat_ro SET statement_timeout = '5s';
ALTER ROLE datachat_ro SET idle_in_transaction_session_timeout = '15s';
ALTER ROLE datachat_ro SET lock_timeout = '2s';
ALTER ROLE datachat_ro SET search_path = public;
ALTER ROLE datachat_ro CONNECTION LIMIT 20;

-- coffee database: nobody gets anything by default; the seeder grants exactly what the read-only role may see.
REVOKE ALL ON DATABASE coffee FROM PUBLIC;
GRANT CONNECT ON DATABASE coffee TO datachat_owner, datachat_ro;
ALTER DATABASE coffee OWNER TO datachat_owner;
\connect coffee
ALTER SCHEMA public OWNER TO datachat_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO datachat_ro;

-- app database with pgvector
\connect postgres
CREATE DATABASE datachat_app OWNER datachat_app;
REVOKE ALL ON DATABASE datachat_app FROM PUBLIC;
GRANT CONNECT ON DATABASE datachat_app TO datachat_app;
\connect datachat_app
CREATE EXTENSION IF NOT EXISTS vector;     -- needs superuser, so it is done here once, not by the app
ALTER SCHEMA public OWNER TO datachat_app;
