"""Initial PostgreSQL schema from the published DDL."""
from pathlib import Path

from alembic import op

revision = "001_init"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    ddl = Path(__file__).resolve().parents[1].joinpath("001_init.sql").read_text(encoding="utf-8")
    # The published SQL also supports standalone psql. Alembic supplies the
    # outer transaction here, including the lock and alembic_version write.
    lines = [line for line in ddl.splitlines() if line.strip() not in {"BEGIN;", "COMMIT;"}]
    op.get_bind().exec_driver_sql("\n".join(lines), execution_options={"no_parameters": True})


def downgrade():
    raise RuntimeError("Forward-only migrations")
