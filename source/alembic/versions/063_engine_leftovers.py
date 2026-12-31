"""엔진 저장소에 남은 것(ADM 03.08 ⑫, PR 리뷰 영역 3)

문서를 읽은 뒤 엔진에 올린 파일과 잡 결과를 바로 지운다. 다시 한 번 내고도 지우지
못한 것의 엔진 쪽 참조(파일 · 잡 id)와 오류 코드만 문서 읽기에 남긴다. 03.08 삭제
처리가 이것을 다시 지우고 엔진 저장소 행을 판정한다. 환자 정보와 파일명은 없다.
이미 쌓인 읽기는 비워 둔다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "063"
down_revision = "062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "document_readings",
        sa.Column("engine_left", sa.JSON().with_variant(JSONB(), "postgresql")),
    )


def downgrade() -> None:
    with op.batch_alter_table("document_readings") as batch:
        batch.drop_column("engine_left")
