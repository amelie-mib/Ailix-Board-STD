"""기록 질문에 엔진 답변을 남긴다(의료진, 12-16 00:20 PO A-3)

record_questions 에 더하는 열:
- shown: 화면에 올린 답변 문장과 인용([{id, text, citations[{documentId, page,
  polygons}]}]). 인용이 붙지 않아 숨긴 문장과 엔진 원답은 남기지 않는다.
- hidden: 숨긴 문장 수
- engine_conversation: 엔진 대화 번호(같은 대화의 다음 질문이 이어 묻는다)
- engine_job: 엔진 질문 작업 번호([답변 중단]이 취소한다)
- picked: 05.05a 로 문서를 고른 대화인지. 고르지 않은 대화는 보낼 때의 요약 포함
  문서 전체로 묻는다(Q-303).
- error_code: 막거나 실패한 코드(CHAT_DOCUMENT_EXCLUDED · ENGINE_COPY_MISSING 등).
  어느 안내를 보일지 정하는 코드만 있고 본문은 없다.
질문 문장은 이미 text 열에 있다. 이미 쌓인 기록은 비워 둔다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "067"
down_revision = "066"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("record_questions") as batch:
        batch.add_column(sa.Column("shown", JSON))
        batch.add_column(sa.Column("hidden", sa.Integer))
        batch.add_column(sa.Column("engine_conversation", sa.String(128)))
        batch.add_column(sa.Column("engine_job", sa.String(128)))
        batch.add_column(sa.Column("error_code", sa.String(40)))
        batch.add_column(sa.Column("picked", sa.Boolean))


def downgrade() -> None:
    with op.batch_alter_table("record_questions") as batch:
        for name in (
            "picked",
            "error_code",
            "engine_job",
            "engine_conversation",
            "hidden",
            "shown",
        ):
            batch.drop_column(name)
