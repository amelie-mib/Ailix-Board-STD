"""운영콘솔 문서 처리 작업 번호와 재처리 요청(ADM 04.01 ~ 04.03), 오류 기록(04.05),
인입 규칙 위반 표."""

import sqlalchemy as sa

from alembic import op

revision = "052"
down_revision = "051"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    # 작업 번호 JOB-nnn. 접수 건마다 처음 처리 한 줄, 운영자 재처리 요청마다 한 줄.
    # 처음 처리 줄은 운영콘솔이 목록을 읽을 때 번호를 준다(삭제 요청 DEL 번호와 같다)
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("case_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("intake_case_id", sa.BigInteger()),
        sa.Column("request_id", sa.String(36)),
        sa.Column("idempotency_key", sa.String(64)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result_stage", sa.String(16)),
        sa.Column("result_status", sa.String(20)),
        sa.Column("scope", sa.String(24)),
        sa.Column("positions", sa.JSON()),
        sa.Column("reason", sa.String(500)),
        sa.Column("actor_ref", sa.String(200)),
        sa.Column("actor_name", sa.String(80)),
        sa.Column("base_revision", sa.Integer()),
        sa.Column("approved_seq", sa.Integer()),
        sa.Column("new_revision", sa.Integer()),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("finished_at", TZ),
        sa.UniqueConstraint("tenant", "seq"),
        sa.UniqueConstraint("intake_case_id"),
        sa.UniqueConstraint("request_id"),
        sa.UniqueConstraint("tenant", "idempotency_key"),
    )
    op.create_index(None, "processing_jobs", ["case_id"])
    op.create_index(None, "processing_jobs", ["tenant", "state"])
    # 오류 기록(ADM 04.05). 의료진 화면 번호와 오류 코드, 관련 작업 번호만 남긴다
    op.create_table(
        "error_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("error_ref", sa.String(32), nullable=False),
        sa.Column("group_ref", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("screen_id", sa.String(16), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("job_seq", sa.Integer()),
        sa.Column("account_hash", sa.String(64)),
        sa.Column("incident_ref", sa.String(32)),
        sa.Column("at", TZ, nullable=False),
        sa.UniqueConstraint("error_ref"),
    )
    op.create_index(None, "error_records", ["tenant", "at"])
    op.create_index(None, "error_records", ["group_ref"])
    # 보존 기간이 지나 지운 오류 기록의 날짜 · 종류별 건수
    op.create_table(
        "error_tallies",
        sa.Column("tenant", sa.String(64), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("kind", sa.String(32), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
    )
    # 인입 규칙 위반의 사유와 가린 위치. 환자 폴더 이름과 파일명은 남기지 않는다
    op.add_column("intake_files", sa.Column("reason", sa.String(24)))
    op.add_column("intake_files", sa.Column("folder", sa.String(240)))
    op.add_column("intake_files", sa.Column("group_key", sa.String(64)))
    op.add_column("intake_files", sa.Column("saved_at", TZ))


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This downgrade requires a live data check.")
    if op.get_bind().scalar(
        sa.text(
            "SELECT 1 FROM processing_jobs WHERE kind = 'REPROCESS' "
            "AND state IN ('ACCEPTED', 'READING') LIMIT 1"
        )
    ):
        raise RuntimeError(
            "A reprocess request is still running. Wait for it to finish before "
            "going back past revision 052."
        )
    with op.batch_alter_table("intake_files") as batch:
        batch.drop_column("saved_at")
        batch.drop_column("group_key")
        batch.drop_column("folder")
        batch.drop_column("reason")
    op.drop_table("error_tallies")
    op.drop_table("error_records")
    op.drop_table("processing_jobs")
