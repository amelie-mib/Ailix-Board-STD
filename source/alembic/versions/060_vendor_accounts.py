"""외부 지원 건별 임시 계정(ADM 08.06a)

`vendor_accounts`: 지원 건마다 소속을 밝혀 요청하고 보안담당자가 승인한 임시 계정.
유효 시간이 지나거나 회수하면 쓰지 못한다. 로그인 아이디(ext-…)와 비밀번호 해시만
두고 비밀번호 원문은 남기지 않는다(승인 때 한 번만 보인다).
"""

import sqlalchemy as sa

from alembic import op

revision = "060"
down_revision = "059"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "vendor_accounts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("ticket_ref", sa.String(32), nullable=False),
        sa.Column("affiliation", sa.String(40), nullable=False),
        sa.Column("purpose", sa.String(60), nullable=False),
        sa.Column("allowed_menus", sa.JSON(), nullable=False),
        sa.Column("starts_at", TZ, nullable=False),
        sa.Column("expires_at", TZ, nullable=False),
        sa.Column("approver_subject", sa.String(64), nullable=False),
        sa.Column("requested_by", sa.String(200), nullable=False),
        sa.Column("requested_name", sa.String(80), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("login", sa.String(16)),
        sa.Column("password_hash", sa.String(150)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("decided_by", sa.String(200)),
        sa.Column("decided_name", sa.String(80)),
        sa.Column("decided_at", TZ),
        sa.Column("reject_reason", sa.String(200)),
        sa.Column("revoked_by", sa.String(200)),
        sa.Column("revoked_name", sa.String(80)),
        sa.Column("ended_at", TZ),
        sa.Column("last_login_at", TZ),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
        sa.UniqueConstraint("tenant", "login"),
    )


def downgrade() -> None:
    op.drop_table("vendor_accounts")
