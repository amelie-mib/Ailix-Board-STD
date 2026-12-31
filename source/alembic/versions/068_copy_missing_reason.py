"""질문 사본 없음의 원인과 엔진 사본 정리 감사(Q-302, 12-16 PO)

- error_records.copy_missing_reason · original_available: ENGINE_COPY_MISSING 오류
  기록의 원인(PURGED_AFTER_PROCESSING · PURGED_BY_RETENTION · NOT_FOUND)과 원본 파일
  남음 여부(ADM 04.05 ⑧-1). 다른 오류와 이 리비전 전 기록은 비워 둔다.
- engine_copies.audited_at: 처리 직후 정리를 접수 건마다 ENGINE_STORE_DELETED 로
  남긴 시각. 이 리비전 전 기록과 03.08 · 07.06 이 남긴 사본은 감사를 다시 쓰지 않도록
  채운다.

번호는 의료진 브랜치의 066 · 067 과 겹치지 않게 068 이고 부모는 운영콘솔 head(066)다.
"""

import sqlalchemy as sa

from alembic import op

revision = "068"
down_revision = "066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "error_records", sa.Column("copy_missing_reason", sa.String(32), nullable=True)
    )
    op.add_column(
        "error_records", sa.Column("original_available", sa.Boolean(), nullable=True)
    )
    op.add_column(
        "engine_copies",
        sa.Column("audited_at", sa.DateTime(timezone=True), nullable=True),
    )
    # 이미 있는 사본은 감사를 새로 쓰지 않는다(처리 시각을 알 수 없는 과거 정리)
    op.execute("UPDATE engine_copies SET audited_at = tried_at WHERE state <> 'kept'")


def downgrade() -> None:
    with op.batch_alter_table("engine_copies") as batch:
        batch.drop_column("audited_at")
    with op.batch_alter_table("error_records") as batch:
        batch.drop_column("original_available")
        batch.drop_column("copy_missing_reason")
