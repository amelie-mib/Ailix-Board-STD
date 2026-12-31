"""운영콘솔 승인 요청 표(ADM 02.04, 12-21 PO)

진행 상태만 두는 표다. 영구 기록은 audit_events 에 있어 되돌릴 때 행이 있어도 지운다.
이 리비전 전에 다른 자리(검증 결과의 impacts, deletion_tracks.approval_by)에 남아 있던
승인 대기는 옮기지 않고 지운다. 요청한 사람이 다시 요청한다.
"""

import sqlalchemy as sa

from alembic import op

revision = "base085"
down_revision = "base084"
branch_labels = None
depends_on = None

INDEX = "uq_console_approvals_pending"


def upgrade() -> None:
    op.create_table(
        "console_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("target_ref", sa.String(length=64), nullable=False),
        sa.Column("target_version", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("requested_by", sa.String(length=200), nullable=False),
        sa.Column("requested_name", sa.String(length=80), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("approval_ref", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(length=200), nullable=True),
        sa.Column("decided_name", sa.String(length=80), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decide_request", sa.String(length=36), nullable=True),
        sa.Column("reject_reason", sa.String(length=500), nullable=True),
        sa.Column("result_ref", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_console_approvals")),
        sa.UniqueConstraint(
            "tenant", "request_id", name="uq_console_approvals_request"
        ),
    )
    # 같은 대상의 대기 요청은 한 건만
    op.create_index(
        INDEX,
        "console_approvals",
        ["tenant", "kind", "target_ref"],
        unique=True,
        sqlite_where=sa.text("state = 'PENDING'"),
        postgresql_where=sa.text("state = 'PENDING'"),
    )
    op.execute(
        "DELETE FROM hospital_policy_validations "
        "WHERE CAST(impacts AS TEXT) LIKE '%\"APPROVAL_REQUEST\"%'"
    )
    op.execute(
        "UPDATE deletion_tracks SET approval_by = NULL WHERE approval_by IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="console_approvals")
    op.drop_table("console_approvals")
