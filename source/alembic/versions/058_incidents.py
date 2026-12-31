"""기술 지원과 장애 기록(ADM 08.01)

장애와 설치 점검 기록 `incidents`. 참조번호(INC-021), 구성 요소, 원인 영역, 상태,
담당자, 연결한 문의번호(ERR-…)와 조치 기록을 남긴다. 메모에 환자 정보를 쓰지 않는다.
"""

import sqlalchemy as sa

from alembic import op

revision = "058"
down_revision = "057"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "incidents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(60), nullable=False),
        sa.Column("component", sa.String(32)),
        sa.Column("cause_area", sa.String(16)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("owner_subject", sa.String(64)),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("error_refs", sa.JSON(), nullable=False),
        sa.Column("actions", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("closed_at", TZ),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )


def downgrade() -> None:
    op.drop_table("incidents")
