"""재처리 요청 주체(공용 재처리 시작, 12-15 PO 의료진 묶음 4 후속 연계)

의료진 [다시 처리](07.01)도 운영자 재처리(04.03)와 같은 처리 작업 줄로 들어간다.
운영자 재처리 중 판정과 의료진 '운영자 재처리 결과 안내'가 운영자 작업만 세도록
요청한 쪽을 남긴다. 이미 있는 재처리 줄은 모두 운영자가 요청한 것이다.
"""

import sqlalchemy as sa

from alembic import op

revision = "055"
down_revision = "054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("processing_jobs", sa.Column("requester", sa.String(16)))
    op.execute(
        "UPDATE processing_jobs SET requester = 'OPERATOR' WHERE kind = 'REPROCESS'"
    )


def downgrade() -> None:
    with op.batch_alter_table("processing_jobs") as batch:
        batch.drop_column("requester")
