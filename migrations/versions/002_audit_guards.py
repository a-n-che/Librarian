"""Protect the append-only audit trail, including accidental bulk mutations."""
from alembic import op

revision = "002_audit_guards"
down_revision = "001_init"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION guard_audit_log() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE retention integer;
        BEGIN
            IF TG_OP = 'DELETE' AND current_setting('librarian.retention_cleanup', true) = 'on' THEN
                SELECT COALESCE((SELECT value::text::int FROM settings
                    WHERE key = 'security.audit_retention_days'), 180) INTO retention;
                IF OLD.occurred_at < CURRENT_TIMESTAMP - make_interval(days => retention) THEN
                    RETURN OLD;
                END IF;
            END IF;
            RAISE EXCEPTION 'audit_log is append-only' USING ERRCODE = '42501';
        END;
        $$
    """)
    op.execute("""CREATE TRIGGER guard_audit_rows BEFORE UPDATE OR DELETE ON audit_log
                  FOR EACH ROW EXECUTE FUNCTION guard_audit_log()""")
    op.execute("""CREATE TRIGGER guard_audit_truncate BEFORE TRUNCATE ON audit_log
                  FOR EACH STATEMENT EXECUTE FUNCTION guard_audit_log()""")


def downgrade():
    raise RuntimeError("Forward-only migrations")
