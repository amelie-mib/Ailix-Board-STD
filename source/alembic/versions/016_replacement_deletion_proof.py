"""재접수 삭제 예정 해제 자격의 해시. 기존 예약은 그대로 실행된다."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "016"
down_revision: str | Sequence[str] | None = "015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("cases", sa.Column("deletion_schedule_proof_hash", sa.String(64)))


def downgrade() -> None:
    op.drop_column("cases", "deletion_schedule_proof_hash")
