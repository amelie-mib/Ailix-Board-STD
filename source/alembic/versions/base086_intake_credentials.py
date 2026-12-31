"""받는 곳 접속 비밀번호 표(ADM 03.09 ⑬-1, 12-21 PO)

SMB 로 바로 접속하는 받는 곳의 비밀번호를 암호문으로만 둔다. 병원 설정과 이력에는
이 줄의 번호만 남는다. 되돌리면 비밀번호가 사라지므로 받는 곳마다 다시 입력한다.
"""

import sqlalchemy as sa

from alembic import op

revision = "base086"
down_revision = "base085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intake_credentials",
        sa.Column("ref", sa.String(length=36), nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("source_ref", sa.String(length=64), nullable=False),
        sa.Column("account", sa.String(length=200), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("key_id", sa.String(length=16), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_by", sa.String(length=200), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("ref", name=op.f("pk_intake_credentials")),
    )
    op.create_index(
        op.f("ix_intake_credentials_tenant"), "intake_credentials", ["tenant"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_intake_credentials_tenant"), table_name="intake_credentials")
    op.drop_table("intake_credentials")
