"""07.03 선택 반영으로 열린 초안의 기준과 재시도 식별자."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "017"
down_revision: str | Sequence[str] | None = "016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("review_drafts", sa.Column("compared_from_id", sa.BigInteger()))
    op.add_column(
        "review_drafts",
        sa.Column(
            "comparison", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
        ),
    )
    op.create_index(
        "uq_review_comparison_parent",
        "review_drafts",
        ["compared_from_id"],
        unique=True,
    )


def downgrade() -> None:
    parents = op.get_bind().scalar(
        sa.text("SELECT COUNT(*) FROM review_drafts WHERE compared_from_id IS NOT NULL")
    )
    if parents:
        raise RuntimeError(
            "Selective review drafts need 017. Restore a pre-upgrade backup."
        )
    op.drop_index("uq_review_comparison_parent", table_name="review_drafts")
    op.drop_column("review_drafts", "comparison")
    op.drop_column("review_drafts", "compared_from_id")
