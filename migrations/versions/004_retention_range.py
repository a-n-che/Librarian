"""Compare audit retention in elapsed days without constructing an oversized interval."""
from alembic import op

revision = "004_retention_range"
down_revision = "003_runtime_privileges"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    schema = conn.dialect.identifier_preparer.quote_identifier(
        conn.exec_driver_sql("SELECT current_schema()").scalar_one())
    # jsonb settings integers can exceed both the PostgreSQL interval day field
    # and Python datetime. A longer retention must never shorten the retention.
    conn.exec_driver_sql(f"""
        CREATE FUNCTION audit_retention_expired(stamp timestamptz) RETURNS boolean
        LANGUAGE sql STABLE SET search_path = pg_catalog, {schema}, pg_temp AS $$
            SELECT (extract(epoch FROM CURRENT_TIMESTAMP) - extract(epoch FROM stamp)) / 86400 >
                COALESCE((SELECT value::text::numeric FROM settings
                          WHERE key='security.audit_retention_days'), 180)
        $$
    """)
    conn.exec_driver_sql("REVOKE ALL ON FUNCTION audit_retention_expired(timestamptz) FROM PUBLIC")
    conn.exec_driver_sql("""
        CREATE OR REPLACE FUNCTION guard_audit_log() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='DELETE' AND current_setting('librarian.retention_cleanup', true)='on'
                AND audit_retention_expired(OLD.occurred_at) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'audit_log is append-only' USING ERRCODE = '42501';
        END;
        $$
    """)
    conn.exec_driver_sql(f"""
        CREATE OR REPLACE FUNCTION prune_expired_audit(cutoff timestamptz, batch_size integer)
        RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, {schema}, pg_temp AS $$
        DECLARE removed integer;
        BEGIN
            IF batch_size IS NULL OR batch_size NOT BETWEEN 1 AND 10000 OR cutoff IS NULL THEN
                RAISE EXCEPTION 'invalid audit cleanup arguments' USING ERRCODE = '22023';
            END IF;
            PERFORM set_config('librarian.retention_cleanup', 'on', true);
            WITH batch AS (
                SELECT id FROM audit_log WHERE occurred_at < cutoff AND audit_retention_expired(occurred_at)
                ORDER BY occurred_at LIMIT batch_size FOR UPDATE SKIP LOCKED
            )
            DELETE FROM audit_log a USING batch WHERE a.id=batch.id;
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed;
        END;
        $$
    """)


def downgrade():
    raise RuntimeError("Forward-only migrations")
