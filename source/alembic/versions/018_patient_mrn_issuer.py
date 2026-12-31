"""접수에서 제공한 등록번호 발급기관. 종전 자료의 기관은 미확인이다."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "018"
down_revision: str | Sequence[str] | None = "017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("cases", sa.Column("patient_mrn_issuer", sa.String(120)))


def downgrade() -> None:
    op.drop_column("cases", "patient_mrn_issuer")
