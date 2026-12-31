"""파기 API 의 엔진 삭제 기록(커밋 J, 12-15 PO 결정)

- cases.engine_purge: 파기 API(/api/v1/admin/cases/{id}/purge)가 03.08 과 같은
  절차로 엔진 대화와 사본을 지운 기록. 엔진 쪽 번호 · 상태 · 시각만 있다.
  이미 파기한 접수는 비워 둔다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "066"
down_revision = "065"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column("cases", sa.Column("engine_purge", JSON))


def downgrade() -> None:
    with op.batch_alter_table("cases") as batch:
        batch.drop_column("engine_purge")
