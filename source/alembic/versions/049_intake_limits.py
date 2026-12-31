"""운영콘솔 v2.1.0 새 접수 제한 신호(ADM 05.03, 12-14 PO 결정 D-01)."""

import sqlalchemy as sa

from alembic import op

revision = "049"
down_revision = "048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 사유(LICENSE_EXPIRED, MAINTENANCE, STORAGE_FULL)마다 한 줄. 줄이 있으면 제한 중
    op.create_table(
        "intake_limits",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("reason", sa.String(32), primary_key=True),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_by", sa.String(200)),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    if op.get_bind().scalar(sa.text("SELECT 1 FROM intake_limits LIMIT 1")):
        raise RuntimeError(
            "A new-intake limit is active. End it in the console before going back "
            "past revision 049."
        )
    op.drop_table("intake_limits")
