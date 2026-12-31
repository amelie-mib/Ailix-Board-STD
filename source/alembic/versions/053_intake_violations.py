"""인입 규칙 위반 기록(12-14 PO 지시 4번, ADM 04.01, 의료진 03.02b ⑪)

위반 사유 코드를 기획 이름으로 바꾸고, 담당 의료진 참조 · 파일 수 · 기준값 · 상태를
더한다. 폴더 경로 원문은 저장하지 않는다(같은 위치 판단은 group_key 해시).
"""

import sqlalchemy as sa

from alembic import op

revision = "053"
down_revision = "052"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)
RENAMED = (("FOLDER_NAME", "FOLDER_NAME_INVALID"), ("FILE_TYPE", "FORMAT_NOT_ALLOWED"))


def upgrade() -> None:
    op.add_column("intake_files", sa.Column("owner_ref", sa.String(200)))
    op.add_column("intake_files", sa.Column("files", sa.Integer()))
    op.add_column("intake_files", sa.Column("limit_value", sa.Integer()))
    op.add_column("intake_files", sa.Column("violation_state", sa.String(12)))
    op.add_column("intake_files", sa.Column("resolved_at", TZ))
    for old, new in RENAMED:
        op.execute(
            sa.text(
                "UPDATE intake_files SET reason = :new WHERE reason = :old"
            ).bindparams(old=old, new=new)
        )
    # 앞서 남은 위반 줄은 미해결 한 파일로 본다
    op.execute(
        "UPDATE intake_files SET violation_state = 'OPEN', files = 1 "
        "WHERE outcome = 'VIOLATION'"
    )


def downgrade() -> None:
    for old, new in RENAMED:
        op.execute(
            sa.text(
                "UPDATE intake_files SET reason = :old WHERE reason = :new"
            ).bindparams(old=old, new=new)
        )
    with op.batch_alter_table("intake_files") as batch:
        batch.drop_column("resolved_at")
        batch.drop_column("violation_state")
        batch.drop_column("limit_value")
        batch.drop_column("files")
        batch.drop_column("owner_ref")
