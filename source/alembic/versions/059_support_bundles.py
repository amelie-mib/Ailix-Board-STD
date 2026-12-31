"""장애 분석 자료(ADM 08.02)

`support_bundles`: 장애 참조번호(INC-…)마다 만든 분석 자료. 포함 항목, 병원 승인 번호,
검사 결과, 반출 결정을 남긴다. 자료에는 버전, 구성 요소 상태, 오류 코드, 시각, 요청
참조번호만 담고 환자 정보, 파일명, 문서 내용은 담지 않는다. 검사에 걸리거나 반출을
거절한 자료는 내용을 지운다.
"""

import sqlalchemy as sa

from alembic import op

revision = "059"
down_revision = "058"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "support_bundles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("incident_ref", sa.String(16), nullable=False),
        sa.Column("include", sa.JSON(), nullable=False),
        sa.Column("approval_ref", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("content", sa.Text()),
        sa.Column("digest", sa.String(64)),
        sa.Column("size", sa.Integer()),
        sa.Column("check_hits", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(200), nullable=False),
        sa.Column("requested_name", sa.String(80), nullable=False),
        sa.Column("decided_by", sa.String(200)),
        sa.Column("decided_name", sa.String(80)),
        sa.Column("decided_at", TZ),
        sa.Column("reject_reason", sa.String(200)),
        sa.Column("downloads", sa.Integer(), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )


def downgrade() -> None:
    op.drop_table("support_bundles")
