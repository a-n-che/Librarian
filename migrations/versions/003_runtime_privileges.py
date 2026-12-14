"""Runtime CRUD without DDL; audit deletion only through a bounded retention function."""
from alembic import op

revision = "003_runtime_privileges"
down_revision = "002_audit_guards"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    schema = conn.exec_driver_sql("SELECT current_schema()").scalar_one()
    ident = conn.dialect.identifier_preparer.quote_identifier(schema)
    # Pin lookup to the trusted migration schema and make the temp schema last.
    # The function clamps the cutoff independent of what the caller requests.
    conn.exec_driver_sql(f"""
        CREATE FUNCTION prune_expired_audit(cutoff timestamptz, batch_size integer)
        RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, {ident}, pg_temp
        AS $$
        DECLARE retention integer; removed integer;
        BEGIN
            IF batch_size IS NULL OR batch_size NOT BETWEEN 1 AND 10000 OR cutoff IS NULL THEN
                RAISE EXCEPTION 'invalid audit cleanup arguments' USING ERRCODE = '22023';
            END IF;
            SELECT COALESCE((SELECT value::text::int FROM settings
                WHERE key='security.audit_retention_days'), 180) INTO retention;
            PERFORM set_config('librarian.retention_cleanup', 'on', true);
            WITH batch AS (
                SELECT id FROM audit_log
                WHERE occurred_at < LEAST(cutoff, CURRENT_TIMESTAMP - make_interval(days => retention))
                ORDER BY occurred_at LIMIT batch_size FOR UPDATE SKIP LOCKED
            )
            DELETE FROM audit_log a USING batch WHERE a.id=batch.id;
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed;
        END;
        $$
    """)
    conn.exec_driver_sql("REVOKE ALL ON FUNCTION prune_expired_audit(timestamptz,integer) FROM PUBLIC")
    # Self-managed test schemas can be migrated by their own owner. Compose
    # provisions two distinct logins before starting app and index workers.
    if conn.exec_driver_sql("SELECT current_user = 'librarian_migrator'").scalar_one():
        conn.exec_driver_sql("""
            GRANT SELECT, INSERT, UPDATE, DELETE ON
                users, api_keys, knowledge_bases, kb_permissions, documents, chunks,
                jobs, search_sessions, search_revisions, settings, pipeline_errors,
                metrics_counters TO librarian_runtime
        """)
        conn.exec_driver_sql("GRANT SELECT, INSERT ON audit_log TO librarian_runtime")
        conn.exec_driver_sql("GRANT EXECUTE ON FUNCTION prune_expired_audit(timestamptz,integer) TO librarian_runtime")


def downgrade():
    raise RuntimeError("Forward-only migrations")
