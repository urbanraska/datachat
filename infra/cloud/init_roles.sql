-- One-time setup of roles and databases on Cloud SQL. Safe to run again (every step checks first).
-- Run as the built-in admin user (postgres) with:  psql -v owner_pw=... -v ro_pw=... -v app_pw=... -f init_roles.sql
-- The passwords come from Secret Manager (see 02_init_database.sh). They are never written into this file.
--
-- Same design as the local Docker setup in infra/postgres/init, adapted for Cloud SQL:
--   * Cloud SQL's admin user is not a true superuser, so it must be a MEMBER of a role before it can own things for it.
--   * The read-only role is made here with plain SQL, NOT through Terraform, so it is not placed in cloudsqlsuperuser.

\set ON_ERROR_STOP on

-- 1. Roles -------------------------------------------------------------------------------------------------------
SELECT 'CREATE ROLE datachat_owner LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'datachat_owner') \gexec
SELECT 'CREATE ROLE datachat_ro LOGIN'    WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'datachat_ro')    \gexec
SELECT 'CREATE ROLE datachat_app LOGIN'   WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'datachat_app')   \gexec

ALTER ROLE datachat_owner PASSWORD :'owner_pw';
ALTER ROLE datachat_ro    PASSWORD :'ro_pw';
ALTER ROLE datachat_app   PASSWORD :'app_pw';

-- The read-only role is read-only in three independent ways: no write privileges (granted at seed time),
-- read-only transactions by default, and server-side time limits.
ALTER ROLE datachat_ro SET default_transaction_read_only = on;
ALTER ROLE datachat_ro SET statement_timeout = '5s';
ALTER ROLE datachat_ro SET idle_in_transaction_session_timeout = '15s';
ALTER ROLE datachat_ro SET lock_timeout = '2s';
ALTER ROLE datachat_ro SET search_path = public;
ALTER ROLE datachat_ro CONNECTION LIMIT 10;   -- a db-f1-micro server allows few connections in total

-- 2. The admin must be a member of the roles it creates objects for (needed on Cloud SQL, harmless elsewhere)
GRANT datachat_owner TO CURRENT_USER;
GRANT datachat_app   TO CURRENT_USER;

-- 3. The shop database ---------------------------------------------------------------------------------------------
SELECT 'CREATE DATABASE coffee OWNER datachat_owner' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'coffee') \gexec
REVOKE ALL ON DATABASE coffee FROM PUBLIC;
GRANT CONNECT ON DATABASE coffee TO datachat_owner, datachat_ro;
\connect coffee
ALTER SCHEMA public OWNER TO datachat_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO datachat_ro;

-- 4. The app's own database, with pgvector ------------------------------------------------------------------------
\connect postgres
SELECT 'CREATE DATABASE datachat_app OWNER datachat_app' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'datachat_app') \gexec
REVOKE ALL ON DATABASE datachat_app FROM PUBLIC;
GRANT CONNECT ON DATABASE datachat_app TO datachat_app;
\connect datachat_app
CREATE EXTENSION IF NOT EXISTS vector;      -- the admin installs it once; the app never needs that power
ALTER SCHEMA public OWNER TO datachat_app;

\echo 'roles and databases are ready'
