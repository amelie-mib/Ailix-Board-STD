"""접수 건 문서 번호 저장(12-22 PO)

문서 이름 '{종류} {번호}'의 번호를 접수 건의 자리마다 저장한다. 같은 원본을 다른
접수 건에서 다시 읽어도 이미 승인한 접수 건의 번호가 바뀌지 않게 한다. 기존 행은
비워 두고, 다음 승인 때 그때 화면의 번호로 채운다.
"""

import sqlalchemy as sa

from alembic import op

revision = "base087"
down_revision = "base086"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("case_documents") as batch:
        batch.add_column(sa.Column("doc_number", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("doc_number_kind", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("case_documents") as batch:
        batch.drop_column("doc_number_kind")
        batch.drop_column("doc_number")
