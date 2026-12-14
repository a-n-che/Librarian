#!/bin/sh
# Initialize an empty dedicated metadata database or adopt an earlier development volume.
(
set -eu
: "${PG_MIGRATOR_PASSWORD:?Generate the migration and runtime passwords first}"
: "${PG_RUNTIME_PASSWORD:?Generate the migration and runtime passwords first}"
export PGPASSWORD="$POSTGRES_PASSWORD"
psql -X -q --set=ON_ERROR_STOP=1 --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" <<'SQL'
\getenv migrator_password PG_MIGRATOR_PASSWORD
\getenv runtime_password PG_RUNTIME_PASSWORD
BEGIN;
SELECT pg_advisory_xact_lock(7273819401440);
SELECT 'CREATE ROLE librarian_migrator' WHERE to_regrole('librarian_migrator') IS NULL \gexec
SELECT 'CREATE ROLE librarian_runtime' WHERE to_regrole('librarian_runtime') IS NULL \gexec
ALTER ROLE librarian_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'migrator_password';
ALTER ROLE librarian_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'runtime_password';
REVOKE CREATE ON SCHEMA public FROM PUBLIC, librarian_runtime;
GRANT CREATE, USAGE ON SCHEMA public TO librarian_migrator;
GRANT USAGE ON SCHEMA public TO librarian_runtime;
-- Only move known application tables/functions. A bootstrap superuser may own
-- system objects too, so a database-wide REASSIGN OWNED is inappropriate here.
SELECT format('ALTER TABLE public.%I OWNER TO librarian_migrator', c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='public' AND c.relkind='r' AND c.relname IN
    ('users','api_keys','knowledge_bases','kb_permissions','documents','chunks','jobs','audit_log',
     'search_sessions','search_revisions','settings','pipeline_errors','metrics_counters','alembic_version')
  AND c.relowner <> 'librarian_migrator'::regrole \gexec
SELECT format('ALTER FUNCTION %s OWNER TO librarian_migrator', p.oid::regprocedure)
  FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname='public' AND (p.oid=to_regprocedure('public.guard_audit_log()')
        OR p.oid=to_regprocedure('public.audit_retention_expired(timestamptz)')
        OR p.oid=to_regprocedure('public.prune_expired_audit(timestamptz,integer)'))
  AND p.proowner <> 'librarian_migrator'::regrole \gexec
-- Also supports a volume previously upgraded to revision 003 by its operator.
SELECT format('GRANT SELECT,INSERT,UPDATE,DELETE ON public.%I TO librarian_runtime', c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='public' AND c.relkind='r' AND c.relname IN
    ('users','api_keys','knowledge_bases','kb_permissions','documents','chunks','jobs',
     'search_sessions','search_revisions','settings','pipeline_errors','metrics_counters') \gexec
SELECT 'GRANT SELECT,INSERT ON public.audit_log TO librarian_runtime'
  WHERE to_regclass('public.audit_log') IS NOT NULL \gexec
SELECT 'GRANT EXECUTE ON FUNCTION public.prune_expired_audit(timestamptz,integer) TO librarian_runtime'
  WHERE to_regprocedure('public.prune_expired_audit(timestamptz,integer)') IS NOT NULL \gexec
COMMIT;
SQL
)
