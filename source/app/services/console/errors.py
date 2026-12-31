"""ADM 04.05 오류 기록

의료진 화면이 문의번호와 함께 보인 오류를 화면 번호와 코드로만 남긴다. 문서 내용, 질문
문장, 파일명, 환자 정보는 받지 않는다(TEST-ADM-ERR-02). 번호는 서버가 정하고, 같은
requestId 는 같은 번호를 돌려준다(같은 문의번호는 두 번 기록하지 않음).

같은 원인(오류 코드, 의료진 화면 번호, 관련 작업이 같고 정한 분 안에 다시 남)은 처음
기록의 번호(group_ref)로 묶는다 [제안].

질문 사본 없음(ENGINE_COPY_MISSING)은 원인과 원본 남음 여부를 함께 남긴다(⑧-1, Q-302).
원인은 그 접수 건의 감사 ENGINE_STORE_DELETED 정리 계기로 정한다.
"""

import re
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.console import DeletionTrack, ErrorRecord, ErrorTally, ProcessingJob
from app.models.documents import Document
from app.models.mediup import Case, CaseDocument
from app.services import clock, engine_cleanup
from app.services.console import jobs, policy, retention

UPLOAD_ERROR = "UPLOAD_ERROR"
SUMMARY_MISSING = "SUMMARY_MISSING"
PROCESS_FAILED = "PROCESS_FAILED"
SOURCE_OPEN_ERROR = "SOURCE_OPEN_ERROR"
CHAT_SUSPENDED = "CHAT_SUSPENDED"
CHAT_SEARCH_FAILED = "CHAT_SEARCH_FAILED"
LIST_LOAD_FAILED = "LIST_LOAD_FAILED"
AUTH_SERVER_ERROR = "AUTH_SERVER_ERROR"
DOC_OPEN_ERROR = "DOC_OPEN_ERROR"
PASSWORD_CHANGE_ERROR = "PASSWORD_CHANGE_ERROR"
# 04.05 ④ 칩 순서(12-14 Figma: '요약 결과 없음'을 문서 처리 실패 다음에)
KINDS = (
    SOURCE_OPEN_ERROR,
    CHAT_SUSPENDED,
    PROCESS_FAILED,
    SUMMARY_MISSING,
    UPLOAD_ERROR,
    LIST_LOAD_FAILED,
    AUTH_SERVER_ERROR,
    DOC_OPEN_ERROR,
    CHAT_SEARCH_FAILED,
    PASSWORD_CHANGE_ERROR,
)
# 오류 종류와 의료진 화면(04.05 명세). 화면 번호로 종류를 정한다
SCREEN_KIND = {
    "03.02a": UPLOAD_ERROR,
    "04.03": SUMMARY_MISSING,
    "04.11": PROCESS_FAILED,
    "04.12": SOURCE_OPEN_ERROR,
    "05.07b": CHAT_SUSPENDED,
    "05.04b": CHAT_SEARCH_FAILED,
    "C-08": LIST_LOAD_FAILED,
    "02.02": AUTH_SERVER_ERROR,
    "02.05": DOC_OPEN_ERROR,
    "04.08": DOC_OPEN_ERROR,
    "02.01a": PASSWORD_CHANGE_ERROR,
}
# 로그인 전 화면. 계정을 모르므로 영향받은 계정 수에 넣지 않는다
PRELOGIN = frozenset({"02.02", "02.01a"})
# 오류 코드는 대문자 코드만. 문장을 담을 수 없게 한다
CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")
REF = re.compile(r"^ERR-[0-9A-F]{8}$")
SEOUL = ZoneInfo("Asia/Seoul")

NEW, REPEATED, LINKED = "NEW", "REPEATED", "LINKED"


def account_hash(tenant: str, reference: str) -> str:
    return sha256(f"{tenant}\x00{reference}".encode()).hexdigest()


def new_ref() -> str:
    return "ERR-" + secrets.token_hex(4).upper()


def aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


async def _job_seq(db: AsyncSession, tenant: str, job_ref: str | None) -> int | None:
    """관련 작업은 번호만. 이 병원의 작업이 아니면 남기지 않는다"""
    seq = jobs.parse(job_ref) if job_ref else None
    if seq is None:
        return None
    found = await db.scalar(
        select(ProcessingJob.seq).where(
            ProcessingJob.tenant == tenant, ProcessingJob.seq == seq
        )
    )
    return found


async def _group(
    db: AsyncSession,
    tenant: str,
    code: str,
    screen: str,
    job_seq: int | None,
    now: datetime,
) -> str | None:
    window = now - timedelta(minutes=settings.mediup_console_error_group_minutes)
    same_job = (
        ErrorRecord.job_seq.is_(None)
        if job_seq is None
        else ErrorRecord.job_seq == job_seq
    )
    found: str | None = await db.scalar(
        select(ErrorRecord.group_ref)
        .where(
            ErrorRecord.tenant == tenant,
            ErrorRecord.code == code,
            ErrorRecord.screen_id == screen,
            same_job,
            ErrorRecord.at >= window,
        )
        .order_by(ErrorRecord.at.desc())
        .limit(1)
    )
    return found


# 04.05 ⑧-1 질문 사본 없음의 원인(Figma 04.05 kind 값 칸)
COPY_MISSING = "ENGINE_COPY_MISSING"
PURGED_AFTER_PROCESSING = "PURGED_AFTER_PROCESSING"
PURGED_BY_RETENTION = "PURGED_BY_RETENTION"
NOT_FOUND = "NOT_FOUND"
# 03.08 감사의 대상(deletions.ENTITY, 참조는 DEL-001)
DELETION_ENTITY = "DeletionRequest"


async def copy_missing(
    db: AsyncSession, tenant: str, job_seq: int | None
) -> tuple[str, bool | None]:
    """(원인, 원본 남음 여부). 관련 작업으로 접수 건을 찾지 못하면 (NOT_FOUND, None)"""
    if job_seq is None:
        return NOT_FOUND, None
    job = await db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.tenant == tenant, ProcessingJob.seq == job_seq
        )
    )
    case = await db.get(Case, job.case_id) if job is not None else None
    if case is None:
        return NOT_FOUND, None
    return await cleanup_cause(db, tenant, case), await originals_left(db, case)


async def cleanup_cause(db: AsyncSession, tenant: str, case: Case) -> str:
    """그 접수 건의 ENGINE_STORE_DELETED 정리 계기. 보존 기간이나 삭제(03.08 · 파기
    API)가 있으면 그것이 앞선다(다시 처리로 되살리지 않는 쪽). 068 전 기록은 계기 값이
    없고 03.08 · 파기 API 만 남겼으니 RETENTION 으로 읽는다"""
    labels = [
        f"DEL-{seq:03d}"
        for seq in await db.scalars(
            select(DeletionTrack.seq).where(
                DeletionTrack.tenant == tenant, DeletionTrack.case_id == case.id
            )
        )
    ]
    rows = await db.scalars(
        select(AuditEvent).where(
            or_(
                and_(
                    AuditEvent.entity == engine_cleanup.CASE_ENTITY,
                    AuditEvent.entity_id == case.public_id,
                ),
                and_(
                    AuditEvent.entity == DELETION_ENTITY,
                    AuditEvent.entity_id.in_(labels),
                ),
            )
        )
    )
    found: set[str] = set()
    for row in rows:
        detail = row.detail or {}
        if detail.get("event") != engine_cleanup.STORE_DELETED:
            continue
        found.add(str(detail.get("cleanupTrigger") or engine_cleanup.RETENTION))
    if engine_cleanup.RETENTION in found:
        return PURGED_BY_RETENTION
    if engine_cleanup.AFTER_PROCESSING in found:
        return PURGED_AFTER_PROCESSING
    return NOT_FOUND


async def originals_left(db: AsyncSession, case: Case) -> bool:
    """그 접수 건 문서의 원본이 모두 남았는지. 파기하면 문서 행을 지운다"""
    wanted = {
        d
        for d in await db.scalars(
            select(CaseDocument.document_id).where(CaseDocument.case_id == case.id)
        )
        if d is not None
    }
    if not wanted:
        return False
    kept = set(await db.scalars(select(Document.id).where(Document.id.in_(wanted))))
    return kept == wanted


async def report(
    db: AsyncSession,
    tenant: str,
    *,
    screen_id: str,
    code: str,
    job_ref: str | None,
    request_id: str,
    account: str | None,
) -> str:
    """오류 하나를 남기고 문의번호를 돌려준다. 같은 requestId 는 같은 번호"""
    for _ in range(3):
        earlier = await db.get(ErrorRecord, request_id)
        if earlier is not None:
            return earlier.error_ref
        now = clock.now()
        job_seq = await _job_seq(db, tenant, job_ref)
        reason, original = (
            await copy_missing(db, tenant, job_seq)
            if code == COPY_MISSING
            else (None, None)
        )
        ref = new_ref()
        group = await _group(db, tenant, code, screen_id, job_seq, now)
        db.add(
            ErrorRecord(
                id=request_id,
                tenant=tenant,
                error_ref=ref,
                group_ref=group or ref,
                kind=SCREEN_KIND[screen_id],
                screen_id=screen_id,
                code=code,
                job_seq=job_seq,
                account_hash=None if screen_id in PRELOGIN else account,
                at=now,
                copy_missing_reason=reason,
                original_available=original,
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            continue
        return ref
    raise RuntimeError("error ref collision")


async def expire(db: AsyncSession, tenant: str) -> int:
    """보존 기간(접속기록과 같은 03.04 ⑤-1 [제안])이 지난 기록을 지우고 건수만 남긴다

    기간을 정하지 않았으면 지우지 않는다.
    """
    value = await policy.applied_value(db, tenant, retention.AREA)
    item = value["classes"][retention.ACCESS_LOG]
    if not retention.is_set(item):
        return 0
    cutoff = retention.add_period(clock.now(), -int(item["duration"]), item["unit"])
    old = list(
        await db.scalars(
            select(ErrorRecord).where(
                ErrorRecord.tenant == tenant, ErrorRecord.at < cutoff
            )
        )
    )
    if not old:
        return 0
    counts: dict[tuple[Any, str], int] = {}
    for row in old:
        key = (aware(row.at).astimezone(SEOUL).date(), row.kind)
        counts[key] = counts.get(key, 0) + 1
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    for (day, kind), n in counts.items():
        statement = insert(ErrorTally).values(
            tenant=tenant, day=day, kind=kind, count=n
        )
        await db.execute(
            statement.on_conflict_do_update(
                index_elements=["tenant", "day", "kind"],
                set_={"count": ErrorTally.count + n},
            )
        )
    await db.execute(
        delete(ErrorRecord).where(ErrorRecord.id.in_([row.id for row in old]))
    )
    await db.commit()
    return len(old)
