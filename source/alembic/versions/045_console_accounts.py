"""운영콘솔 v2.1.0 계정: 역할 · 직위 · 운영 역할, 담당 교수, 콘솔 세션, 병원 설정."""

import sqlalchemy as sa

from alembic import op

revision = "045"
down_revision = "044"
branch_labels = None
depends_on = None

ACCOUNTS = "local_clinical_accounts"
NEW_TABLES = ("account_supervisors", "console_sessions", "hospital_settings")


def upgrade() -> None:
    op.add_column(ACCOUNTS, sa.Column("position", sa.String(12)))
    op.add_column(ACCOUNTS, sa.Column("approve_exception", sa.JSON()))
    op.add_column(
        ACCOUNTS,
        sa.Column("ops_roles", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        ACCOUNTS,
        sa.Column("extra_permissions", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        ACCOUNTS,
        sa.Column(
            "dual_console", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        ACCOUNTS,
        sa.Column(
            "dept_intake_view", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(ACCOUNTS, sa.Column("created_at", sa.DateTime(timezone=True)))
    op.create_table(
        "account_supervisors",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(64), nullable=False, index=True),
        sa.Column("supervisor", sa.String(64), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(140), nullable=False),
    )
    op.create_table(
        "console_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(64), nullable=False, index=True),
        sa.Column("account_version", sa.Integer(), nullable=False),
        sa.Column("parent_token_hash", sa.String(64)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "hospital_settings",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied_by", sa.String(140), nullable=False),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    db = op.get_bind()
    held = db.scalar(
        sa.text(
            f"SELECT 1 FROM {ACCOUNTS} WHERE CAST(ops_roles AS TEXT) <> '[]' "
            "OR position IS NOT NULL OR role NOT IN ('clinician', 'intake') LIMIT 1"
        )
    ) or any(
        db.scalar(sa.text(f"SELECT 1 FROM {name} LIMIT 1"))
        for name in ("account_supervisors", "hospital_settings")
    )
    if held:
        raise RuntimeError(
            "Console v2.1.0 accounts or hospital settings require revision 045. "
            "Keep the current release or restore a verified pre-upgrade backup."
        )
    for name in reversed(NEW_TABLES):
        op.drop_table(name)
    with op.batch_alter_table(ACCOUNTS) as batch:
        for column in (
            "created_at",
            "dept_intake_view",
            "dual_console",
            "extra_permissions",
            "ops_roles",
            "approve_exception",
            "position",
        ):
            batch.drop_column(column)
