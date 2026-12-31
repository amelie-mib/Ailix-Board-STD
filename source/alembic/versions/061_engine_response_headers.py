"""엔진 응답 머리글을 문서 읽기에 남긴다(ADM 04.02 ④, 08.02 ③, Q-236)

엔진을 부를 때마다 응답 머리글 x-request-id, x-engine_vendor-processing-ms,
x-engine_vendor-version 을 문서 읽기 기록에 남긴다. 성공한 호출도 남긴다. AI 엔진사에 장애
분석을 맡길 때 엔진 쪽 기록을 찾는 값이다. 이미 쌓인 읽기는 비워 둔다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "061"
down_revision = "060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("document_readings", sa.Column("engine_request_id", sa.String(128)))
    op.add_column("document_readings", sa.Column("engine_processing_ms", sa.Integer()))
    op.add_column("document_readings", sa.Column("engine_version", sa.String(64)))
    op.add_column(
        "document_readings",
        sa.Column("engine_calls", sa.JSON().with_variant(JSONB(), "postgresql")),
    )


def downgrade() -> None:
    with op.batch_alter_table("document_readings") as batch:
        batch.drop_column("engine_calls")
        batch.drop_column("engine_version")
        batch.drop_column("engine_processing_ms")
        batch.drop_column("engine_request_id")
