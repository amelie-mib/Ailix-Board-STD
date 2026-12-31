"""운영콘솔 v2.1.0 보존과 삭제(ADM 03.04 · 03.08), 설정 초안의 기준 버전(03.06)."""

import sqlalchemy as sa

from alembic import op

revision = "050"
down_revision = "049"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("hospital_setting_drafts", sa.Column("base_version", sa.Integer()))
    op.create_table(
        "retention_holds",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("case_id", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("placed_by", sa.String(200), nullable=False),
        sa.Column("placed_at", TZ, nullable=False),
        sa.Column("released_at", TZ),
        sa.Column("released_by", sa.String(200)),
        sa.Column("release_reason", sa.String(500)),
        sa.Column("approval_ref", sa.String(64)),
        sa.Column("release_request", sa.String(36)),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    op.create_index(None, "retention_holds", ["tenant", "case_id"])
    op.create_table(
        "deletion_tracks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("deletion_id", sa.BigInteger(), nullable=False),
        sa.Column("case_id", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("classes", sa.JSON(), nullable=False),
        sa.Column("next_due", TZ),
        sa.Column("purged_at", TZ),
        sa.Column("backup_due", TZ),
        sa.Column("policy_version", sa.Integer()),
        sa.Column("executed_by", sa.String(200)),
        sa.Column("cancel_role", sa.String(16)),
        sa.Column("cancelled_by", sa.String(200)),
        sa.Column("cancel_reason", sa.String(500)),
        sa.Column("run_request", sa.String(36)),
        sa.Column("approval_by", sa.String(200)),
        sa.Column("last_error", sa.String(64)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("deletion_id"),
    )
    op.create_index(None, "deletion_tracks", ["tenant", "state"])
    op.create_table(
        "purge_confirmations",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("confirmed_by", sa.String(200), nullable=False),
        sa.Column("confirmed_name", sa.String(80), nullable=False),
        sa.Column("confirmed_at", TZ, nullable=False),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    bind = op.get_bind()
    for table in ("retention_holds", "deletion_tracks", "purge_confirmations"):
        if bind.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")):  # noqa: S608
            raise RuntimeError(
                f"{table} has rows (deletion evidence). Export them before going "
                "back past revision 050."
            )
    op.drop_table("purge_confirmations")
    op.drop_table("deletion_tracks")
    op.drop_table("retention_holds")
    with op.batch_alter_table("hospital_setting_drafts") as batch:
        batch.drop_column("base_version")
