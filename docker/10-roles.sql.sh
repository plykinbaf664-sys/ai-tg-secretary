#!/bin/sh
set -eu
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v ON_ERROR_STOP=1 \
  -v app_role="$POSTGRES_APP_USER" -v app_password="$POSTGRES_APP_PASSWORD" \
  -v migration_password="$POSTGRES_MIGRATION_PASSWORD" <<'SQL'
CREATE ROLE secretary_migrate LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD :'migration_password';
CREATE ROLE :"app_role" LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD :'app_password';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CREATE, USAGE ON SCHEMA public TO secretary_migrate;
GRANT USAGE ON SCHEMA public TO :"app_role";
ALTER DEFAULT PRIVILEGES FOR ROLE secretary_migrate
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_role";
ALTER DEFAULT PRIVILEGES FOR ROLE secretary_migrate
  GRANT USAGE, SELECT ON SEQUENCES TO :"app_role";
CREATE SCHEMA secretary_evidence;
CREATE FUNCTION secretary_evidence.cluster_id() RETURNS text
  LANGUAGE SQL SECURITY DEFINER SET search_path TO pg_catalog
  RETURN (SELECT system_identifier::text FROM pg_catalog.pg_control_system());
REVOKE ALL ON FUNCTION secretary_evidence.cluster_id() FROM PUBLIC;
GRANT USAGE ON SCHEMA secretary_evidence TO :"app_role";
GRANT EXECUTE ON FUNCTION secretary_evidence.cluster_id() TO :"app_role";
SQL
