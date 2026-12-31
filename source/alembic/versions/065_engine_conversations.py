"""질문 기능의 엔진 대화 기록과 파트 첫 쪽(커밋 I, 12-15 PO 결정)

- engine_conversations: 질문 기능이 엔진에 만든 대화. 03.08 삭제가
  엔진 사본을 지우기 전에 이 대화를 먼저 지운다. 엔진 쪽 번호 · 상태 ·
  시각과 응답 머리글 요약만 있다.
- engine_copies.first_page: 파트의 첫 쪽이 문서의 몇 쪽인지. 답변
  인용의 쪽을 문서 쪽으로 바꾼다. 이미 쌓인 기록은 비워 둔다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "065"
down_revision = "064"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(JSONB(), "postgresql")
PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("engine_copies", sa.Column("first_page", sa.Integer))
    op.create_table(
        "engine_conversations",
        sa.Column("id", PK, primary_key=True),
        sa.Column("case_id", PK, nullable=False),
        sa.Column("conversation_id", sa.String(128), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("job_ids", JSON, nullable=False),
        sa.Column("trace", JSON),
        sa.Column("code", sa.String(80)),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("used_at", TZ, nullable=False),
        sa.Column("deleted_at", TZ),
        sa.UniqueConstraint(
            "conversation_id", name="uq_engine_conversations_conversation_id"
        ),
    )
    op.create_index(
        "ix_engine_conversations_case_id", "engine_conversations", ["case_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_engine_conversations_case_id", table_name="engine_conversations")
    op.drop_table("engine_conversations")
    with op.batch_alter_table("engine_copies") as batch:
        batch.drop_column("first_page")
