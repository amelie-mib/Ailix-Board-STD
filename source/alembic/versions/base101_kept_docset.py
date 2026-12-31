"""검토 초안에 07.03 [현재 초안 유지]로 받아들인 문서 묶음을 둔다(12-22 PO).

열 하나를 더하는 리비전. 값이 없으면 지금처럼 기준 판의 문서 묶음과 비교한다.
"""

import sqlalchemy as sa

from alembic import op

revision = "base101"
down_revision = "base100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("review_drafts") as batch:
        batch.add_column(sa.Column("kept_manifest_hash", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("review_drafts") as batch:
        batch.drop_column("kept_manifest_hash")
