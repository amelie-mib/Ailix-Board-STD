"""운영콘솔 v2.1.0 표 (docs/design/ma-console-v210.md)"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TZ, Base


class AccountSupervisor(Base):
    """전공의 · 진료지원 계정의 담당 교수 지정(ADM 02.02 ⑤-4). 종료일은 필수."""

    __tablename__ = "account_supervisors"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(64), index=True)
    supervisor: Mapped[str] = mapped_column(String(64))
    ends_on: Mapped[date] = mapped_column(Date)
    ended_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    created_at: Mapped[datetime] = mapped_column(TZ)
    actor: Mapped[str] = mapped_column(String(140))


class ConsoleSession(Base):
    """운영콘솔 브라우저 세션. 원문 토큰은 저장하지 않는다."""

    __tablename__ = "console_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(64), index=True)
    account_version: Mapped[int] = mapped_column(Integer)
    # 겸임 계정이 의료진 화면에서 들어온 세션(ADM 00.02).
    # 의료진 세션이 끝나면 함께 끝난다
    parent_token_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    expires_at: Mapped[datetime] = mapped_column(TZ, index=True)
    created_at: Mapped[datetime] = mapped_column(TZ)


class HospitalSetting(Base):
    """적용된 병원 설정 값. 설정 초안과 적용(ADM 03.05)은 묶음 4에서 쓴다."""

    __tablename__ = "hospital_settings"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer)
    applied_at: Mapped[datetime] = mapped_column(TZ)
    applied_by: Mapped[str] = mapped_column(String(140))


class HospitalSettingDraft(Base):
    """설정 초안(ADM 03.09 ⑫ 등).

    적용 전 확인(ADM 03.05, 묶음 4)을 거쳐 hospital_settings 로 간다.
    """

    __tablename__ = "hospital_setting_drafts"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer)
    saved_at: Mapped[datetime] = mapped_column(TZ)
    saved_by: Mapped[str] = mapped_column(String(140))
    # 같은 저장 요청을 두 번 받으면 처음 결과를 돌려준다
    request_id: Mapped[str | None] = mapped_column(String(36), default=None)
    # 이 초안을 처음 만들 때 적용 중이던 정책 버전(03.06 ② '기준 설정')
    base_version: Mapped[int | None] = mapped_column(Integer, default=None)


class HospitalPolicyState(Base):
    """기관의 적용 중인 정책 버전(P-n)과 설정 초안 번호(D-n). ADM 03.01 · 03.05"""

    __tablename__ = "hospital_policy_state"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    active_version: Mapped[int] = mapped_column(Integer, default=0)
    draft_seq: Mapped[int] = mapped_column(Integer, default=0)
    applied_at: Mapped[datetime | None] = mapped_column(TZ, default=None)


class HospitalPolicyVersion(Base):
    """적용 한 번. 적용 작업과 대상별 반영 결과(ADM 03.05a · 03.05b, 03.07 이력)"""

    __tablename__ = "hospital_policy_versions"
    __table_args__ = (
        UniqueConstraint("tenant", "request_id", name="uq_policy_versions_request"),
    )
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), unique=True)
    request_id: Mapped[str] = mapped_column(String(36))
    # APPLYING · SUCCEEDED · FAILED
    state: Mapped[str] = mapped_column(String(16))
    draft_seq: Mapped[int] = mapped_column(Integer)
    changes: Mapped[Any] = mapped_column(JSON)
    targets: Mapped[Any] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(String(500))
    approval_ref: Mapped[str | None] = mapped_column(String(64), default=None)
    applied_by: Mapped[str] = mapped_column(String(140))
    applied_at: Mapped[datetime] = mapped_column(TZ)
    completed_at: Mapped[datetime | None] = mapped_column(TZ, default=None)


class HospitalPolicyValidation(Base):
    """[검증 실행] 결과(ADM 03.05 ⑨). 설정 초안이 바뀌면 지운다"""

    __tablename__ = "hospital_policy_validations"
    __table_args__ = (Index("ix_policy_validations_tenant", "tenant"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    base_version: Mapped[int] = mapped_column(Integer)
    draft_seq: Mapped[int] = mapped_column(Integer)
    diff_hash: Mapped[str] = mapped_column(String(64))
    impacts: Mapped[Any] = mapped_column(JSON)
    errors: Mapped[Any] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(String(140))
    created_at: Mapped[datetime] = mapped_column(TZ)


class IntakeSourceStatus(Base):
    """받는 곳의 연결 확인 결과와 마지막 인입(ADM 03.09 ④). 설정이 아닌 실행 상태"""

    __tablename__ = "intake_source_status"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    checked_at: Mapped[datetime] = mapped_column(TZ)
    error_ref: Mapped[str | None] = mapped_column(String(32), default=None)
    last_intake_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    # 마지막으로 읽을 때 저장이 끝나지 않아 기다린 폴더 수(05.01 ⑧-1 기다리는 파일 묶음)
    waiting_groups: Mapped[int | None] = mapped_column(Integer, default=None)


class IntakeCredential(Base):
    """받는 곳 접속 비밀번호(ADM 03.09 ⑬-1). 암호문만 둔다

    병원 설정과 설정 초안은 이 줄의 번호(ref)만 가리킨다. 인증에 실패하면 다음 시도까지
    기다려 병원 계정이 잠기지 않게 한다(failures · retry_at).
    """

    __tablename__ = "intake_credentials"
    ref: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64), index=True)
    source_ref: Mapped[str] = mapped_column(String(64))
    account: Mapped[str] = mapped_column(String(200))
    ciphertext: Mapped[str] = mapped_column(Text)
    key_id: Mapped[str] = mapped_column(String(16))
    changed_at: Mapped[datetime] = mapped_column(TZ)
    changed_by: Mapped[str] = mapped_column(String(200))
    failures: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[datetime | None] = mapped_column(TZ, default=None)

    def __repr__(self) -> str:
        return "IntakeCredential(***)"


class IntakeDepartment(Base):
    """진료과(ADM 03.09a ⑤ ⑨). 계정의 소속 선택 목록(02.05)과 같은 원본.

    기본 담당은 설정 초안을 거치지 않고 바로 적용한다(03.09a 적용 규칙).
    """

    __tablename__ = "intake_departments"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    default_assignee: Mapped[str | None] = mapped_column(String(64), default=None)
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TZ)
    actor: Mapped[str] = mapped_column(String(140))


class ScanFolder(Base):
    """의료진 계정마다 받는 곳 아래 만든 스캔 폴더(ADM 03.09a ⑥).

    환자 폴더 이름과 파일명은 남기지 않는다.
    """

    __tablename__ = "scan_folders"
    __table_args__ = (
        UniqueConstraint("tenant", "source_ref", "subject"),
        Index("ix_scan_folders_tenant", "tenant", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    source_ref: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(64))
    dept: Mapped[str] = mapped_column(String(80))
    folder_name: Mapped[str] = mapped_column(String(160))
    # CREATED · CREATING · FAILED · INACTIVE · RENAMED(이름 다름) · UNREACHABLE
    status: Mapped[str] = mapped_column(String(16))
    fail_reason: Mapped[str | None] = mapped_column(String(32), default=None)
    last_intake_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    old_path: Mapped[str | None] = mapped_column(String(260), default=None)
    old_until: Mapped[datetime | None] = mapped_column(TZ, default=None)
    checked_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    created_at: Mapped[datetime] = mapped_column(TZ)


class IntakeFile(Base):
    """받는 곳에서 읽은 파일 한 개. 같은 파일을 두 번 접수하지 않게 지문만 남긴다."""

    __tablename__ = "intake_files"
    __table_args__ = (
        UniqueConstraint("tenant", "source_ref", "fingerprint"),
        Index("ix_intake_files_case", "case_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    source_ref: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    case_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    # RECEIVED(접수) · VIOLATION(인입 규칙 위반, 확인 필요 폴더로 옮김) · FAILED
    outcome: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(TZ)
    # 인입 규칙 위반(ADM 04.01 위반 표). 리비전 052. 위반 사유 코드, 진료과/담당의
    # 폴더까지만 남긴 위치(환자 폴더 이름은 가림), 같은 폴더 파일을 묶는 해시, 저장 시각
    reason: Mapped[str | None] = mapped_column(String(24), default=None)
    folder: Mapped[str | None] = mapped_column(String(240), default=None)
    group_key: Mapped[str | None] = mapped_column(String(64), default=None)
    saved_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    # 리비전 053(12-14 PO 지시 4번, 의료진 03.02b ⑪). 폴더로 알 수 있는 담당 의료진
    # 참조, 묶음에 든 파일 수(빈 폴더는 0), 적용한 기준값(MB 또는 개수), 상태
    # OPEN(미해결) · RESOLVED(해결). 해결된 줄과 보관 기간이 지난 줄은 감시가 지운다.
    # 폴더 경로 원문은 두지 않는다. 같은 위치인지는 group_key(해시)로 가린다
    owner_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    files: Mapped[int | None] = mapped_column(Integer, default=None)
    limit_value: Mapped[int | None] = mapped_column(Integer, default=None)
    violation_state: Mapped[str | None] = mapped_column(String(12), default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(TZ, default=None)


class IntakeLimit(Base):
    """새 접수 제한 신호. 사유마다 한 줄이고 줄이 있으면 제한 중이다(ADM 05.03, D-01)

    운영콘솔이 켜고 끈다(LICENSE_EXPIRED 05.03, MAINTENANCE 07.07, STORAGE_FULL 05.04).
    의료진 화면은 API-CLN-INTAKE-STATUS 로 읽는다. 시작과 끝은 감사 기록에 남는다.
    """

    __tablename__ = "intake_limits"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    reason: Mapped[str] = mapped_column(String(32), primary_key=True)
    since: Mapped[datetime] = mapped_column(TZ)
    started_by: Mapped[str | None] = mapped_column(String(200), default=None)


class RetentionHold(Base):
    """보존 잠금(ADM 03.04 · 03.08a). 걸려 있으면 기간이 지나도 지우지 않는다

    해제는 해제 권한자가 사유(와 병원 승인 번호)를 적어 한다. 해제는 삭제 실행이 아니다.
    """

    __tablename__ = "retention_holds"
    __table_args__ = (Index(None, "tenant", "case_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    case_id: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(500))
    placed_by: Mapped[str] = mapped_column(String(200))
    placed_at: Mapped[datetime] = mapped_column(TZ)
    released_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    released_by: Mapped[str | None] = mapped_column(String(200), default=None)
    release_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    approval_ref: Mapped[str | None] = mapped_column(String(64), default=None)
    release_request: Mapped[str | None] = mapped_column(String(36), default=None)
    version: Mapped[int] = mapped_column(Integer, default=1)


class DeletionTrack(Base):
    """삭제 요청 하나의 처리 상태(ADM 03.08 · 03.08a). 요청 번호 DEL-nnn

    요청과 취소는 case_deletion_requests 가 원본이다. 이 표는 데이터 종류별 상태,
    다음 처리 예정일, 완전 삭제 결과를 둔다. 환자 정보는 없다.
    """

    __tablename__ = "deletion_tracks"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("deletion_id"),
        Index(None, "tenant", "state"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    deletion_id: Mapped[int] = mapped_column(BigInteger)
    case_id: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(24))
    classes: Mapped[Any] = mapped_column(JSON)
    next_due: Mapped[datetime | None] = mapped_column(TZ, default=None)
    # 다섯 종류를 모두 지운 때(접수 '파기됨'). 종류마다 지운 때는 parts
    purged_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    # 데이터 종류별 삭제 기록 {종류: {state: deleted|failed, at, policyVersion, error}}
    parts: Mapped[Any] = mapped_column(JSON, default=dict, server_default="{}")
    # 첫 종류를 지우기 시작한 때. 이 뒤로는 취소 · 복구 요청을 받지 않는다
    started_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    backup_due: Mapped[datetime | None] = mapped_column(TZ, default=None)
    policy_version: Mapped[int | None] = mapped_column(Integer, default=None)
    executed_by: Mapped[str | None] = mapped_column(String(200), default=None)
    cancel_role: Mapped[str | None] = mapped_column(String(16), default=None)
    cancelled_by: Mapped[str | None] = mapped_column(String(200), default=None)
    cancel_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    run_request: Mapped[str | None] = mapped_column(String(36), default=None)
    # 쓰지 않는다. 승인 요청은 console_approvals 에 있다(리비전 085)
    approval_by: Mapped[str | None] = mapped_column(String(200), default=None)
    last_error: Mapped[str | None] = mapped_column(String(64), default=None)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(TZ)
    updated_at: Mapped[datetime] = mapped_column(TZ)


class ApprovalRequest(Base):
    """2인 승인의 승인 요청(ADM 02.04). 정책 적용 · 완전 삭제 · 복구가 함께 쓴다

    진행 상태만 둔다. 영구 기록은 감사 기록(EVT-APPROVAL)이다. 대상은 종류와 번호뿐이고
    환자 정보와 문서 내용은 없다. 같은 대상의 대기 요청은 부분 유일 색인이 한 건으로
    막는다.
    """

    __tablename__ = "console_approvals"
    __table_args__ = (
        UniqueConstraint("tenant", "request_id", name="uq_console_approvals_request"),
        Index(
            "uq_console_approvals_pending",
            "tenant",
            "kind",
            "target_ref",
            unique=True,
            sqlite_where=text("state = 'PENDING'"),
            postgresql_where=text("state = 'PENDING'"),
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    # POLICY(설정 초안 D-n) · PURGE(삭제 요청 DEL-n) · RESTORE(백업 B-n)
    kind: Mapped[str] = mapped_column(String(16))
    target_ref: Mapped[str] = mapped_column(String(64))
    # 요청할 때 대상의 버전. 승인할 때 다르면 무효
    target_version: Mapped[str] = mapped_column(String(64))
    # PENDING · APPROVED · REJECTED · CANCELLED · EXPIRED · INVALID
    state: Mapped[str] = mapped_column(String(16))
    requested_by: Mapped[str] = mapped_column(String(200))
    requested_name: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str] = mapped_column(String(500))
    # 병원 승인 번호(병원 규정). 2인 승인과는 따로다
    approval_ref: Mapped[str | None] = mapped_column(String(64), default=None)
    request_id: Mapped[str] = mapped_column(String(36))
    requested_at: Mapped[datetime] = mapped_column(TZ)
    expires_at: Mapped[datetime] = mapped_column(TZ)
    decided_by: Mapped[str | None] = mapped_column(String(200), default=None)
    decided_name: Mapped[str | None] = mapped_column(String(80), default=None)
    decided_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    decide_request: Mapped[str | None] = mapped_column(String(36), default=None)
    reject_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    # 승인으로 실행된 작업(설정 적용 작업, 복구 작업 OPS-n). 복구 승인은 한 번만 쓴다
    result_ref: Mapped[str | None] = mapped_column(String(64), default=None)


class PurgeConfirmation(Base):
    """월간 파기 결과 확인(ADM 03.08 ①). 보안담당자가 지난달 목록을 보고 확인한다"""

    __tablename__ = "purge_confirmations"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    confirmed_by: Mapped[str] = mapped_column(String(200))
    confirmed_name: Mapped[str] = mapped_column(String(80))
    confirmed_at: Mapped[datetime] = mapped_column(TZ)


class ProcessingJob(Base):
    """문서 처리 작업 하나(ADM 04.01 ~ 04.03). 작업 번호 JOB-nnn

    접수 건마다 처음 처리(INTAKE) 한 줄, 운영자 재처리 요청(REPROCESS)마다 한 줄.
    접수 건의 마지막 작업은 상태를 접수 건에서 계산하고, 다음 작업이 생기면 그때의
    단계와 상태를 result_* 에 얼린다. 환자 정보, 파일명, 문서 내용은 없다.
    """

    __tablename__ = "processing_jobs"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("intake_case_id"),
        UniqueConstraint("request_id"),
        UniqueConstraint("tenant", "idempotency_key"),
        Index(None, "case_id"),
        Index(None, "tenant", "state"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    case_id: Mapped[int] = mapped_column(BigInteger)
    # INTAKE · REPROCESS
    kind: Mapped[str] = mapped_column(String(16))
    # INTAKE 줄에만 채운다. 접수 건마다 처음 처리는 하나다
    intake_case_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    request_id: Mapped[str | None] = mapped_column(String(36), default=None)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), default=None)
    # INTAKE: LIVE. REPROCESS: ACCEPTED(시작 전) · READING · DONE · PARTIAL · FAILED
    state: Mapped[str] = mapped_column(String(16))
    result_stage: Mapped[str | None] = mapped_column(String(16), default=None)
    result_status: Mapped[str | None] = mapped_column(String(20), default=None)
    # 재처리 요청(04.03). 범위, 다시 읽는 문서 순번, 사유, 요청한 사람
    scope: Mapped[str | None] = mapped_column(String(24), default=None)
    positions: Mapped[list[int] | None] = mapped_column(JSON, default=None)
    reason: Mapped[str | None] = mapped_column(String(500), default=None)
    actor_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    actor_name: Mapped[str | None] = mapped_column(String(80), default=None)
    # 재처리를 요청한 쪽: OPERATOR(04.03) · CLINICIAN(07.01). INTAKE 줄은 비운다
    requester: Mapped[str | None] = mapped_column(String(16), default=None)
    # 요청 때의 AI 결과 번호와 승인본 번호, 끝난 뒤 새 AI 결과 번호
    base_revision: Mapped[int | None] = mapped_column(Integer, default=None)
    approved_seq: Mapped[int | None] = mapped_column(Integer, default=None)
    new_revision: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(TZ)
    finished_at: Mapped[datetime | None] = mapped_column(TZ, default=None)


class ErrorRecord(Base):
    """의료진 화면이 문의번호와 함께 보인 오류 하나(ADM 04.05). 화면 번호와 코드만

    같은 원인(오류 코드, 의료진 화면 번호, 관련 작업이 같고 정한 분 안)은 처음
    기록(group_ref)에 묶는다. 문서 내용, 질문 문장, 파일명, 환자 정보는 받지 않는다.
    """

    __tablename__ = "error_records"
    __table_args__ = (
        UniqueConstraint("error_ref"),
        Index(None, "tenant", "at"),
        Index(None, "group_ref"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    # ERR-XXXXXXXX. 의료진 화면이 보인 번호
    error_ref: Mapped[str] = mapped_column(String(32))
    # 같은 원인의 처음 기록 번호. 처음 기록이면 자기 번호
    group_ref: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    screen_id: Mapped[str] = mapped_column(String(16))
    code: Mapped[str] = mapped_column(String(40))
    job_seq: Mapped[int | None] = mapped_column(Integer, default=None)
    # 영향받은 계정 수를 세는 값(계정 참조의 해시). 로그인 전 화면은 비운다
    account_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    # 장애 기록(08.01) 참조 번호. 묶음 9 가 채운다
    incident_ref: Mapped[str | None] = mapped_column(String(32), default=None)
    at: Mapped[datetime] = mapped_column(TZ)
    # ENGINE_COPY_MISSING 만(04.05 ⑧-1, 068): 원인(PURGED_AFTER_PROCESSING ·
    # PURGED_BY_RETENTION · NOT_FOUND)과 원본 파일 남음 여부. 다른 오류는 None
    copy_missing_reason: Mapped[str | None] = mapped_column(String(32), default=None)
    original_available: Mapped[bool | None] = mapped_column(Boolean, default=None)


class ErrorTally(Base):
    """보존 기간이 지나 지운 오류 기록의 건수(04.05 '지우고 건수만 남김')"""

    __tablename__ = "error_tallies"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class OpsAlert(Base):
    """운영 알림(ADM 01.02). 같은 원인이 다시 나면 새 알림 대신 이벤트를 더한다

    원인을 확인하기 전에는 cause 가 비어 '원인 확인 전'으로 보이고 해결로 바꾸지
    않는다(TEST-ADM-AL-01). 환자 정보, 파일명, 문서 내용은 담지 않는다.
    """

    __tablename__ = "ops_alerts"
    __table_args__ = (UniqueConstraint("tenant", "seq"), Index(None, "tenant", "code"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    # ALT-n 의 n
    seq: Mapped[int] = mapped_column(Integer)
    # 알림 원인 코드(예 CUTOFF_PROCESSING). 같은 코드가 열려 있으면 그 알림에 더한다
    code: Mapped[str] = mapped_column(String(40))
    # WARNING(주의) · CRITICAL(위험)
    level: Mapped[str] = mapped_column(String(12))
    # OPEN(진행 중) · ACTING(조치 중) · RESOLVED(해결) · CLOSED(종료)
    status: Mapped[str] = mapped_column(String(12))
    # 확인한 원인 요약 코드. 비면 '원인 확인 전'
    cause: Mapped[str | None] = mapped_column(String(40), default=None)
    # 의료진 이용 영향 코드 목록(DELAY · READ · QUESTION)
    impact: Mapped[Any] = mapped_column(JSON, default=list)
    assignee_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    version: Mapped[int] = mapped_column(Integer, default=1)
    first_at: Mapped[datetime] = mapped_column(TZ)
    last_at: Mapped[datetime] = mapped_column(TZ)


class OpsAlertEvent(Base):
    """알림의 이벤트 목록(ADM 01.02 ⑤). 시각, 이벤트, 결과(최신이 아래)"""

    __tablename__ = "ops_alert_events"
    __table_args__ = (Index(None, "alert_id", "at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    alert_id: Mapped[str] = mapped_column(String(36))
    at: Mapped[datetime] = mapped_column(TZ)
    # RAISED · RECURRED · ASSIGNED · NOTE · STATUS
    event: Mapped[str] = mapped_column(String(24))
    # 결과 코드나 건수 같은 짧은 값(PENDING · DONE · 건수). 문서 내용은 없다
    result: Mapped[str | None] = mapped_column(String(40), default=None)
    count: Mapped[int | None] = mapped_column(Integer, default=None)
    actor_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    # 담당 지정 메모. 운영 기록이고 환자 본문은 적지 않는다(입력 안내)
    note: Mapped[str | None] = mapped_column(String(500), default=None)


class HealthMark(Base):
    """구성 요소의 마지막 점검 결과와 마지막 정상 시각(ADM 05.01 · 05.02)

    마지막 정상과 지금 상태를 섞지 않으려고 따로 남긴다(TEST-ADM-HL-02). 장애가
    시작된 시각과 정상으로 돌아온 시각은 05.02 복귀 안내에 쓴다. 실행 상태이고 설정이
    아니다.
    """

    __tablename__ = "health_marks"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    # SUMMARY · QUESTION · QUEUE · INTAKE_FOLDER · AUTH · DATABASE · STORAGE · EMR
    component: Mapped[str] = mapped_column(String(24), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    checked_at: Mapped[datetime] = mapped_column(TZ)
    error_code: Mapped[str | None] = mapped_column(String(40), default=None)
    last_ok_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    down_since: Mapped[datetime | None] = mapped_column(TZ, default=None)
    recovered_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    recovered_from: Mapped[datetime | None] = mapped_column(TZ, default=None)


class AuditExport(Base):
    """감사 내보내기 요청과 파일 상태(ADM 06.02 · 06.02a)

    요청 시점의 조회 조건과 원장의 마지막 줄 번호(스냅숏)를 고정한다. 파일은 내려받을
    때 같은 스냅숏으로 다시 만든다(원장은 추가만 되므로 같은 내용). 목적과 승인 번호도
    요청 시점 값이다. 감사 원장 본문은 담지 않는다.
    """

    __tablename__ = "audit_exports"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    # EXP-021 · 스냅숏 S-021 의 번호
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(200))
    purpose: Mapped[str] = mapped_column(String(200))
    approval_ref: Mapped[str | None] = mapped_column(String(64), default=None)
    # 조회 조건(기간, 묶음, 결과, 검색어)과 스냅숏 원장 줄 번호(maxId)
    query: Mapped[dict[str, Any]] = mapped_column(JSON)
    row_count: Mapped[int] = mapped_column(Integer)
    policy_version: Mapped[int | None] = mapped_column(Integer, default=None)
    # QUEUED · RUNNING · READY · FAILED (EXPIRED 는 만료 시각으로 판정)
    status: Mapped[str] = mapped_column(String(16))
    failure_code: Mapped[str | None] = mapped_column(String(40), default=None)
    created_at: Mapped[datetime] = mapped_column(TZ)
    ready_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    expires_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    downloads: Mapped[int] = mapped_column(Integer, default=0)


class Incident(Base):
    """장애와 설치 점검 기록(ADM 08.01)

    참조번호(INC-021)를 기준으로 조치를 쌓는다. 조치 기록은
    `[{at, by, kind, state, note}]`(kind: CREATE · STATE · NOTE · CONTACT · LINK ·
    OWNER · CAUSE). 메모에 환자 정보를 쓰지 않는다(저장 전 경고).
    """

    __tablename__ = "incidents"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    # INCIDENT · INSTALL_CHECK(07.06 ⑮ 가 만든다)
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(60))
    # 05.01 구성 요소 번호(SUMMARY · QUEUE …). 모르면 비운다
    component: Mapped[str | None] = mapped_column(String(32), default=None)
    # PRODUCT · ENGINE · HOSPITAL · JOINT. 확인 전이면 비운다
    cause_area: Mapped[str | None] = mapped_column(String(16), default=None)
    state: Mapped[str] = mapped_column(String(16))
    owner_subject: Mapped[str | None] = mapped_column(String(64), default=None)
    created_by: Mapped[str] = mapped_column(String(200))
    error_refs: Mapped[list[str]] = mapped_column(JSON)
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TZ)
    updated_at: Mapped[datetime] = mapped_column(TZ)
    closed_at: Mapped[datetime | None] = mapped_column(TZ, default=None)


class SupportBundle(Base):
    """장애 분석 자료(ADM 08.02). 자료 번호 SB-001

    시스템관리자가 병원 담당자 확인과 승인 번호를 갖춰 만들고, 보안담당자가 반출을
    승인하거나 거절한다. 반출 승인 전에는 내려받지 못한다. 검사에 걸리거나 거절한
    자료는 내용을 지우고 검사에 걸린 항목 위치만 남긴다(값은 남기지 않는다).
    """

    __tablename__ = "support_bundles"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    incident_ref: Mapped[str] = mapped_column(String(16))
    # VERSIONS · ERRORS
    include: Mapped[list[str]] = mapped_column(JSON)
    approval_ref: Mapped[str] = mapped_column(String(64))
    # AWAITING(반출 대기) · EXPORTED(반출 완료) · CHECK_FAILED(검사 실패) · REJECTED
    state: Mapped[str] = mapped_column(String(16))
    content: Mapped[str | None] = mapped_column(Text, default=None)
    digest: Mapped[str | None] = mapped_column(String(64), default=None)
    size: Mapped[int | None] = mapped_column(Integer, default=None)
    check_hits: Mapped[list[str]] = mapped_column(JSON, default=list)
    requested_by: Mapped[str] = mapped_column(String(200))
    requested_name: Mapped[str] = mapped_column(String(80))
    decided_by: Mapped[str | None] = mapped_column(String(200), default=None)
    decided_name: Mapped[str | None] = mapped_column(String(80), default=None)
    decided_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    reject_reason: Mapped[str | None] = mapped_column(String(200), default=None)
    downloads: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TZ)
    updated_at: Mapped[datetime] = mapped_column(TZ)


class VendorAccount(Base):
    """외부 지원 건별 임시 계정(ADM 08.06a). 요청 번호 AP-021, 로그인 아이디 ext-021

    운영자나 시스템관리자가 지원 건(참조번호, 소속, 지원 내용), 유효 시간, 허용 메뉴,
    승인할 보안담당자를 적어 요청하고, 그 보안담당자가 승인하면 계정이 생긴다.
    유효 시간 밖이거나 회수한 계정은 로그인과 세션 모두 막힌다. 비밀번호 원문은 없다.
    """

    __tablename__ = "vendor_accounts"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
        UniqueConstraint("tenant", "login"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    ticket_ref: Mapped[str] = mapped_column(String(32))
    affiliation: Mapped[str] = mapped_column(String(40))
    purpose: Mapped[str] = mapped_column(String(60))
    allowed_menus: Mapped[list[str]] = mapped_column(JSON)
    starts_at: Mapped[datetime] = mapped_column(TZ)
    expires_at: Mapped[datetime] = mapped_column(TZ)
    approver_subject: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(200))
    requested_name: Mapped[str] = mapped_column(String(80))
    # REQUESTED · ACTIVE · EXPIRED · REVOKED · REJECTED
    state: Mapped[str] = mapped_column(String(16))
    login: Mapped[str | None] = mapped_column(String(16), default=None)
    password_hash: Mapped[str | None] = mapped_column(String(150), default=None)
    version: Mapped[int] = mapped_column(Integer, default=1)
    decided_by: Mapped[str | None] = mapped_column(String(200), default=None)
    decided_name: Mapped[str | None] = mapped_column(String(80), default=None)
    decided_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    reject_reason: Mapped[str | None] = mapped_column(String(200), default=None)
    revoked_by: Mapped[str | None] = mapped_column(String(200), default=None)
    revoked_name: Mapped[str | None] = mapped_column(String(80), default=None)
    ended_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    last_login_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    created_at: Mapped[datetime] = mapped_column(TZ)
    updated_at: Mapped[datetime] = mapped_column(TZ)


class LicenseFile(Base):
    """반입한 제품 라이선스 파일의 검증 기록(ADM 05.03 ⑥ ⑪ ⑫)

    통과한 마지막 파일이 적용 중이다. 파일 본문은 두지 않는다. 이름 · 크기 · SHA-256 ·
    반입 승인 번호와 검증 결과만 남긴다.
    """

    __tablename__ = "license_files"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    file_name: Mapped[str] = mapped_column(String(200))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    approval_ref: Mapped[str] = mapped_column(String(64))
    # PASSED · FAILED. 실패 사유 코드(SIZE · HASH · FORMAT · SIGNATURE · NO_KEY ·
    # PRODUCT · EXPIRED)
    result: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), default=None)
    edition: Mapped[str | None] = mapped_column(String(40), default=None)
    version: Mapped[str | None] = mapped_column(String(40), default=None)
    features: Mapped[list[str]] = mapped_column(JSON, default=list)
    issued_on: Mapped[date | None] = mapped_column(Date, default=None)
    expires_on: Mapped[date | None] = mapped_column(Date, default=None)
    created_by: Mapped[str] = mapped_column(String(200))
    created_name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(TZ)


class EngineLicenseCheck(Base):
    """엔진 라이선스 조회(GET /api/license/status)의 마지막 결과(ADM 05.03 ③)

    기관마다 한 줄이다.
    """

    __tablename__ = "engine_license_checks"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(TZ)
    # 조회에 성공했는지. 실패하면 아래 값은 마지막 성공 값이 아니라 비어 있다
    reachable: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str | None] = mapped_column(String(32), default=None)
    valid: Mapped[bool | None] = mapped_column(Boolean, default=None)
    version: Mapped[str | None] = mapped_column(String(64), default=None)
    expiration_date: Mapped[date | None] = mapped_column(Date, default=None)
    registered_date: Mapped[date | None] = mapped_column(Date, default=None)
    error: Mapped[str | None] = mapped_column(String(64), default=None)


class BackupRun(Base):
    """백업 수행 기록(ADM 07.01). 번호 B-103

    MENINBLOX 저장소 백업은 백업 작업이 보고하고(`python -m app.console_report`),
    엔진 저장소 백업은 AI 엔진사가 수행한 기록을 시스템관리자가 입력한다(⑦-1). 복구
    시험 결과(verify_state)는 생성 결과와 따로 둔다(TEST-ADM-BKP-01).
    """

    __tablename__ = "backup_runs"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    # MENINBLOX · ENGINE, 보고(REPORT) · 입력(MANUAL)
    kind: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    finished_at: Mapped[datetime] = mapped_column(TZ)
    # RUNNING · CREATED · PARTIAL · FAILED
    result: Mapped[str] = mapped_column(String(16))
    scope: Mapped[list[str]] = mapped_column(JSON)
    failed_scope: Mapped[list[str]] = mapped_column(JSON, default=list)
    # 범위별 정합 시점 {DB: iso, FILES: iso}
    scope_times: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    key_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=True)
    # SAME_DEVICE · SEPARATE
    storage: Mapped[str | None] = mapped_column(String(16), default=None)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, default=None)
    performer: Mapped[str | None] = mapped_column(String(80), default=None)
    affiliation: Mapped[str | None] = mapped_column(String(40), default=None)
    retention_days: Mapped[int | None] = mapped_column(Integer, default=None)
    # NONE · PASSED · FAILED
    verify_state: Mapped[str] = mapped_column(String(16))
    verified_on: Mapped[date | None] = mapped_column(Date, default=None)
    verified_by: Mapped[str | None] = mapped_column(String(200), default=None)
    verify_note: Mapped[str | None] = mapped_column(String(200), default=None)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(TZ)


class OpsValidation(Base):
    """운영 작업 전 검증(ADM 07.02 복구 준비 RST-001, 07.03 패키지 검증 PKG-001)

    통과한 마지막 검증만 실행(07.07)에 쓴다. 파일을 바꾸면 새 검증이 앞 검증을 밀어낸다.
    """

    __tablename__ = "ops_validations"
    __table_args__ = (
        UniqueConstraint("tenant", "kind", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    # UPDATE · RESTORE
    kind: Mapped[str] = mapped_column(String(16))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    target_ref: Mapped[str | None] = mapped_column(String(64), default=None)
    file_name: Mapped[str | None] = mapped_column(String(200), default=None)
    size: Mapped[int | None] = mapped_column(Integer, default=None)
    sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    approval_ref: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    passed: Mapped[bool] = mapped_column(Boolean)
    created_by: Mapped[str] = mapped_column(String(200))
    created_name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(TZ)


class OpsOperation(Base):
    """업데이트 · 복구 운영 작업(ADM 07.07 · 07.08 · 07.09). 작업 번호 OPS-041

    브라우저와 따로 서버에 남는다. 단계 결과는 현장 설치 도구가 보고하고
    (`python -m app.console_report ops`), 확인되지 않은 진행률은 만들지 않는다.
    """

    __tablename__ = "ops_operations"
    __table_args__ = (
        UniqueConstraint("tenant", "seq"),
        UniqueConstraint("tenant", "request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    target_ref: Mapped[str] = mapped_column(String(64))
    validation_ref: Mapped[str] = mapped_column(String(16))
    parent_ref: Mapped[str | None] = mapped_column(String(16), default=None)
    recovered_by: Mapped[str | None] = mapped_column(String(16), default=None)
    # RUNNING · SUCCEEDED · FAILED · UNKNOWN · CANCELLED · RESUMED
    state: Mapped[str] = mapped_column(String(16))
    phases: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    failure: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    approval_ref: Mapped[str] = mapped_column(String(64))
    pre_backup_ref: Mapped[str | None] = mapped_column(String(16), default=None)
    engine_backup_ref: Mapped[str | None] = mapped_column(String(16), default=None)
    package_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    versions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_seen_at: Mapped[datetime] = mapped_column(TZ)
    created_by: Mapped[str] = mapped_column(String(200))
    created_name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(TZ)
    updated_at: Mapped[datetime] = mapped_column(TZ)
    resumed_by: Mapped[str | None] = mapped_column(String(200), default=None)
    resumed_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
    version: Mapped[int] = mapped_column(Integer, default=1)


class SetupChecklist(Base):
    """설치와 운영 준비 점검표(ADM 07.06)

    기관마다 한 줄이고 항목별 상태와 인증서 만료일을 둔다.
    """

    __tablename__ = "setup_checklists"
    tenant: Mapped[str] = mapped_column(String(64), primary_key=True)
    items: Mapped[dict[str, Any]] = mapped_column(JSON)
    certificates: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[str | None] = mapped_column(String(200), default=None)
    updated_at: Mapped[datetime | None] = mapped_column(TZ, default=None)
