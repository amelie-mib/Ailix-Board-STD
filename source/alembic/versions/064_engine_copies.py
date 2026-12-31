"""엔진 사본 정리 기록과 엔진 판정(AI 엔진사 3차 회신, 커밋 H)

- engine_copies: 엔진에 올린 파일마다 사본 정리 기록. 지운 작업 번호
  (purged_response_ids)와 다시 조회한 남은 수가 삭제 증거다. 처리 직후 정리와 03.08
  삭제 요청이 같이 쓴다. 엔진 쪽 번호 · 상태 · 시각만 있다.
- document_readings.engine_detail: 마지막 시도의 엔진 판정(04.02 engineCode · engineStep
  · engineJobId · causeUnknown · flags).

063 의 document_readings.engine_left 는 지우지 않고 쓰지 않는다. 이미 쌓인 읽기는 비워
둔다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "064"
down_revision = "063"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(JSONB(), "postgresql")
PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("document_readings", sa.Column("engine_detail", JSON))
    op.create_table(
        "engine_copies",
        sa.Column("id", PK, primary_key=True),
        sa.Column("document_id", PK, nullable=False),
        sa.Column("reading_id", PK),
        sa.Column("file_id", sa.String(128), nullable=False),
        sa.Column("job_ids", JSON, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("purged_response_ids", JSON, nullable=False),
        sa.Column("deleted_at", TZ),
        sa.Column("recheck_at", TZ),
        sa.Column("recheck_total", sa.Integer),
        sa.Column("code", sa.String(80)),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("tried_at", TZ, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("due_at", TZ),
        sa.UniqueConstraint("file_id", name="uq_engine_copies_file_id"),
    )
    op.create_index("ix_engine_copies_document_id", "engine_copies", ["document_id"])
    op.create_index("ix_engine_copies_due_at", "engine_copies", ["due_at"])


def downgrade() -> None:
    op.drop_index("ix_engine_copies_due_at", table_name="engine_copies")
    op.drop_index("ix_engine_copies_document_id", table_name="engine_copies")
    op.drop_table("engine_copies")
    with op.batch_alter_table("document_readings") as batch:
        batch.drop_column("engine_detail")
