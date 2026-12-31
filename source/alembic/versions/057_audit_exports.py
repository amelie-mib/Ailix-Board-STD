"""감사 내보내기(ADM 06.02 · 06.02a)

요청한 조회 조건, 스냅숏(원장 마지막 줄 번호), 업무 목적, 승인 번호, 파일 상태와 만료
시각을 남기는 표 `audit_exports`.
"""

import sqlalchemy as sa

from alembic import op

revision = "057"
down_revision = "056"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "audit_exports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("requested_by", sa.String(200), nullable=False),
        sa.Column("purpose", sa.String(200), nullable=False),
        sa.Column("approval_ref", sa.String(64)),
        sa.Column("query", sa.JSON(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("policy_version", sa.Integer()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("failure_code", sa.String(40)),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("ready_at", TZ),
        sa.Column("expires_at", TZ),
        sa.Column("downloads", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )


def downgrade() -> None:
    op.drop_table("audit_exports")
