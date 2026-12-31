"""운영콘솔 v2.1.0 병원 설정 적용: 정책 상태, 적용 기록, 영향 검증(ADM 03.05)."""

import sqlalchemy as sa

from alembic import op

revision = "048"
down_revision = "047"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)
TABLES = (
    "hospital_policy_validations",
    "hospital_policy_versions",
    "hospital_policy_state",
)


def upgrade() -> None:
    # 의료진 세션마다 발급 때의 자동 로그아웃 분(ADM 03.10 ①, 새 로그인부터 적용)
    op.add_column("clinical_sessions", sa.Column("idle_minutes", sa.Integer()))
    # 기관마다 한 줄: 적용 중인 정책 버전(P-n)과 설정 초안 번호(D-n)
    op.create_table(
        "hospital_policy_state",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("active_version", sa.Integer(), nullable=False),
        sa.Column("draft_seq", sa.Integer(), nullable=False),
        sa.Column("applied_at", TZ),
    )
    # 적용 한 번이 한 줄. 적용 작업(jobId)과 대상별 반영 결과(03.05a · 03.05b)
    op.create_table(
        "hospital_policy_versions",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("job_id", sa.String(36), nullable=False, unique=True),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("draft_seq", sa.Integer(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("targets", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("approval_ref", sa.String(64)),
        sa.Column("applied_by", sa.String(140), nullable=False),
        sa.Column("applied_at", TZ, nullable=False),
        sa.Column("completed_at", TZ),
        sa.UniqueConstraint("tenant", "request_id", name="uq_policy_versions_request"),
    )
    # [검증 실행] 결과. 설정 초안이 바뀌면 지운다(03.05 '검증 무효')
    op.create_table(
        "hospital_policy_validations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("draft_seq", sa.Integer(), nullable=False),
        sa.Column("diff_hash", sa.String(64), nullable=False),
        sa.Column("impacts", sa.JSON(), nullable=False),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(140), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
    )
    op.create_index(
        "ix_policy_validations_tenant", "hospital_policy_validations", ["tenant"]
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    db = op.get_bind()
    if any(db.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")) for table in TABLES):
        raise RuntimeError(
            "Applied hospital settings history requires revision 048. Keep the "
            "current release or restore a verified pre-upgrade backup."
        )
    op.drop_index("ix_policy_validations_tenant", "hospital_policy_validations")
    for table in TABLES:
        op.drop_table(table)
    with op.batch_alter_table("clinical_sessions") as batch:
        batch.drop_column("idle_minutes")
