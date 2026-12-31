"""운영콘솔 보존 기간이 지난 데이터 종류만 지우는 완전 삭제(Q-100 12-14 PO 결정)."""

import sqlalchemy as sa

from alembic import op

revision = "051"
down_revision = "050"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    # 데이터 종류마다 삭제한 때, 근거 정책 버전, 실패 사유. 환자 정보는 없다
    op.add_column(
        "deletion_tracks",
        sa.Column("parts", sa.JSON(), nullable=False, server_default="{}"),
    )
    # 첫 종류를 지우기 시작한 때. 이 뒤로는 취소 · 복구 요청을 받지 않는다
    op.add_column("deletion_tracks", sa.Column("started_at", TZ))


def downgrade() -> None:
    with op.batch_alter_table("deletion_tracks") as batch:
        batch.drop_column("started_at")
        batch.drop_column("parts")
