"""라이선스, 백업, 운영 작업, 설치 점검(ADM 05.03, 07.01 ~ 07.09)

- `license_files`: 반입한 제품 라이선스 파일의 검증 기록. 파일 본문은 두지 않는다.
- `engine_license_checks`: 엔진 라이선스 조회의 마지막 결과(기관마다 한 줄).
- `backup_runs`: 백업 수행 기록과 복구 시험 결과.
- `ops_validations`: 복구 준비 확인과 업데이트 패키지 검증.
- `ops_operations`: 업데이트 · 복구 운영 작업(작업 번호 OPS-…).
- `setup_checklists`: 설치와 운영 준비 점검표.
"""

import sqlalchemy as sa

from alembic import op

revision = "062"
down_revision = "061"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "license_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("file_name", sa.String(200), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("approval_ref", sa.String(64), nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32)),
        sa.Column("edition", sa.String(40)),
        sa.Column("version", sa.String(40)),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("issued_on", sa.Date()),
        sa.Column("expires_on", sa.Date()),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_name", sa.String(80), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )
    op.create_table(
        "engine_license_checks",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("checked_at", TZ, nullable=False),
        sa.Column("reachable", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(32)),
        sa.Column("valid", sa.Boolean()),
        sa.Column("version", sa.String(64)),
        sa.Column("expiration_date", sa.Date()),
        sa.Column("registered_date", sa.Date()),
        sa.Column("error", sa.String(64)),
    )
    op.create_table(
        "backup_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("started_at", TZ),
        sa.Column("finished_at", TZ, nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("scope", sa.JSON(), nullable=False),
        sa.Column("failed_scope", sa.JSON(), nullable=False),
        sa.Column("scope_times", sa.JSON(), nullable=False),
        sa.Column("key_ref", sa.String(200)),
        sa.Column("encrypted", sa.Boolean(), nullable=False),
        sa.Column("storage", sa.String(16)),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("duration_seconds", sa.Integer()),
        sa.Column("performer", sa.String(80)),
        sa.Column("affiliation", sa.String(40)),
        sa.Column("retention_days", sa.Integer()),
        sa.Column("verify_state", sa.String(16), nullable=False),
        sa.Column("verified_on", sa.Date()),
        sa.Column("verified_by", sa.String(200)),
        sa.Column("verify_note", sa.String(200)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )
    op.create_table(
        "ops_validations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("target_ref", sa.String(64)),
        sa.Column("file_name", sa.String(200)),
        sa.Column("size", sa.Integer()),
        sa.Column("sha256", sa.String(64)),
        sa.Column("approval_ref", sa.String(64), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("checks", sa.JSON(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_name", sa.String(80), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.UniqueConstraint("tenant", "kind", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )
    op.create_table(
        "ops_operations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("target_ref", sa.String(64), nullable=False),
        sa.Column("validation_ref", sa.String(16), nullable=False),
        sa.Column("parent_ref", sa.String(16)),
        sa.Column("recovered_by", sa.String(16)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("phases", sa.JSON(), nullable=False),
        sa.Column("failure", sa.JSON()),
        sa.Column("checks", sa.JSON(), nullable=False),
        sa.Column("approval_ref", sa.String(64), nullable=False),
        sa.Column("pre_backup_ref", sa.String(16)),
        sa.Column("engine_backup_ref", sa.String(16)),
        sa.Column("package_sha256", sa.String(64)),
        sa.Column("versions", sa.JSON(), nullable=False),
        sa.Column("last_seen_at", TZ, nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_name", sa.String(80), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("resumed_by", sa.String(200)),
        sa.Column("resumed_at", TZ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("tenant", "request_id"),
    )
    op.create_table(
        "setup_checklists",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("certificates", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.String(200)),
        sa.Column("updated_at", TZ),
    )


def downgrade() -> None:
    for name in (
        "setup_checklists",
        "ops_operations",
        "ops_validations",
        "backup_runs",
        "engine_license_checks",
        "license_files",
    ):
        op.drop_table(name)
