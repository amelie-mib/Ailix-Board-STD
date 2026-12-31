"""운영콘솔 v2.1.0 문서 인입: 설정 초안, 받는 곳 상태, 진료과, 스캔 폴더, 읽은 파일."""

import sqlalchemy as sa

from alembic import op

revision = "047"
down_revision = "046"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)
TABLES = (
    "intake_files",
    "scan_folders",
    "intake_departments",
    "intake_source_status",
    "hospital_setting_drafts",
)


def upgrade() -> None:
    # 자동 인입 건이 들어온 받는 곳. 그 담당 부서(ADM 03.09 ⑤)의 문서접수 화면이 본다
    op.add_column("cases", sa.Column("intake_source_ref", sa.String(64)))
    op.create_table(
        "hospital_setting_drafts",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("saved_at", TZ, nullable=False),
        sa.Column("saved_by", sa.String(140), nullable=False),
        sa.Column("request_id", sa.String(36)),
    )
    op.create_table(
        "intake_source_status",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("source_ref", sa.String(64), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("checked_at", TZ, nullable=False),
        sa.Column("error_ref", sa.String(32)),
        sa.Column("last_intake_at", TZ),
    )
    op.create_table(
        "intake_departments",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(80), primary_key=True),
        sa.Column("default_assignee", sa.String(64)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("actor", sa.String(140), nullable=False),
    )
    op.create_table(
        "scan_folders",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("source_ref", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(64), nullable=False),
        sa.Column("dept", sa.String(80), nullable=False),
        sa.Column("folder_name", sa.String(160), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("fail_reason", sa.String(32)),
        sa.Column("last_intake_at", TZ),
        # 진료과 이동 · 이름 변경 뒤 옛 위치를 받는 기한(ADM 03.09a [제안] 30일)
        sa.Column("old_path", sa.String(260)),
        sa.Column("old_until", TZ),
        sa.Column("checked_at", TZ),
        sa.Column("created_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "source_ref", "subject"),
    )
    op.create_index("ix_scan_folders_tenant", "scan_folders", ["tenant", "status"])
    op.create_table(
        "intake_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("source_ref", sa.String(64), nullable=False),
        # 상대 경로 · 크기 · 수정 시각의 해시. 파일명은 남기지 않는다
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("case_id", sa.BigInteger()),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "source_ref", "fingerprint"),
    )
    op.create_index("ix_intake_files_case", "intake_files", ["case_id"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    db = op.get_bind()
    held = any(
        db.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")) for table in TABLES
    ) or db.scalar(
        sa.text("SELECT 1 FROM cases WHERE intake_source_ref IS NOT NULL LIMIT 1")
    )
    if held:
        raise RuntimeError(
            "Document intake settings, folders or intake records require revision "
            "047. Keep the current release or restore a verified pre-upgrade backup."
        )
    op.drop_index("ix_intake_files_case", "intake_files")
    op.drop_index("ix_scan_folders_tenant", "scan_folders")
    for table in TABLES:
        op.drop_table(table)
    with op.batch_alter_table("cases") as batch:
        batch.drop_column("intake_source_ref")
