"""서비스 및 연계 상태(ADM 05.01 · 05.02)

구성 요소마다 마지막 점검 결과와 마지막 정상 시각, 장애 시작과 복귀 시각을 남기는 표
`health_marks`. 받는 곳 상태에 기다리는 폴더 수 `waiting_groups` 를 더한다.
"""

import sqlalchemy as sa

from alembic import op

revision = "056"
down_revision = "055"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "health_marks",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("component", sa.String(24), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("checked_at", TZ, nullable=False),
        sa.Column("error_code", sa.String(40)),
        sa.Column("last_ok_at", TZ),
        sa.Column("down_since", TZ),
        sa.Column("recovered_at", TZ),
        sa.Column("recovered_from", TZ),
    )
    op.add_column("intake_source_status", sa.Column("waiting_groups", sa.Integer()))


def downgrade() -> None:
    with op.batch_alter_table("intake_source_status") as batch:
        batch.drop_column("waiting_groups")
    op.drop_table("health_marks")
