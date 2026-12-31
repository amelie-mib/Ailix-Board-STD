"""운영콘솔 v2.1.0 담당 재지정: 담당 변경 요청과 진료 예정일."""

import sqlalchemy as sa

from alembic import op

revision = "046"
down_revision = "045"
branch_labels = None
depends_on = None

TABLE = "assignment_requests"


def upgrade() -> None:
    op.add_column("cases", sa.Column("visit_date", sa.Date()))
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("case_id", sa.BigInteger(), nullable=False),
        sa.Column("requester_ref", sa.String(140), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("memo", sa.String(200)),
        sa.Column("requested_ref", sa.String(140)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reject_reason", sa.String(200)),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.String(140)),
        sa.UniqueConstraint("requester_ref", "request_id"),
    )
    op.create_index("ix_assignment_requests_case", TABLE, ["case_id", "state"])
    op.create_index("ix_assignment_requests_tenant", TABLE, ["tenant", "state"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    db = op.get_bind()
    held = db.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) or db.scalar(
        sa.text("SELECT 1 FROM cases WHERE visit_date IS NOT NULL LIMIT 1")
    )
    if held:
        raise RuntimeError(
            "Assignee change requests or visit dates require revision 046. "
            "Keep the current release or restore a verified pre-upgrade backup."
        )
    op.drop_index("ix_assignment_requests_tenant", TABLE)
    op.drop_index("ix_assignment_requests_case", TABLE)
    op.drop_table(TABLE)
    with op.batch_alter_table("cases") as batch:
        batch.drop_column("visit_date")
