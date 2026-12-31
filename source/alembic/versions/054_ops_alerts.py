"""운영 알림과 이벤트(ADM 01.02 알림 상세와 조치 이력)

같은 원인은 한 알림에 이벤트를 더한다. 담당 지정은 version 으로 동시 변경을 막는다.
"""

import sqlalchemy as sa

from alembic import op

revision = "054"
down_revision = "053"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "ops_alerts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("level", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("cause", sa.String(40)),
        sa.Column("impact", sa.JSON(), nullable=False),
        sa.Column("assignee_ref", sa.String(200)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("first_at", TZ, nullable=False),
        sa.Column("last_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
    )
    op.create_index(None, "ops_alerts", ["tenant", "code"])
    op.create_table(
        "ops_alert_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("alert_id", sa.String(36), nullable=False),
        sa.Column("at", TZ, nullable=False),
        sa.Column("event", sa.String(24), nullable=False),
        sa.Column("result", sa.String(40)),
        sa.Column("count", sa.Integer()),
        sa.Column("actor_ref", sa.String(200)),
        sa.Column("note", sa.String(500)),
    )
    op.create_index(None, "ops_alert_events", ["alert_id", "at"])


def downgrade() -> None:
    op.drop_table("ops_alert_events")
    op.drop_table("ops_alerts")
