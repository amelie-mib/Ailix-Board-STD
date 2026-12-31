"""엔진 사본 정리와 삭제 증거(AI 엔진사 3차 회신 3-1 ~ 3-7, 커밋 H-6)

엔진에 올린 파일은 작업이 끝나면 `agent_service` 가 바로 지운다
(`DELETE /v2/files/{id}?purge_derived=true`). 여기서는 그 기록(engine_copies 표)을
남긴다. 정한 시간(ENGINE_INDEX_SETTLE_SECONDS, 기본 60초) 뒤 derived 를 다시 불러
남은 작업 수를 적고, total_count 가 0 이거나 404 면 끝이다. 지우지 못했거나 다시
조회에 남았으면 간격을 두고 다시 지운다. 24시간 넘게 남으면 운영 알림(01.02)에
건수만 올린다.

03.08 삭제 요청의 엔진 저장소 행도 같은 기록과 같은 함수(`apply_purge`,
`apply_recheck`)를 쓴다. 엔진 쪽 번호와 상태 · 시각만 다루고 파일명과 환자 정보는
없다.

감사 ENGINE_STORE_DELETED 에는 정리 계기(`cleanupTrigger`)를 넣는다(Q-302, 12-16 PO):
처리 직후 정리는 AFTER_PROCESSING 이고 접수 건마다 한 번(`audit_cases`), 03.08 삭제
요청 · 보존 기간 · 파기 API 는 RETENTION, 07.06 ⑳-1 점검은 SETUP_CHECK 다. 감사에는
작업 번호, 남은 수, 정리 계기만 있고 파일명과 파일 번호는 없다.
"""

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.mediup import (
    Case,
    CaseDocument,
    DocumentReading,
    EngineCopy,
    ReadingStatus,
)
from app.services import audit_log, clock
from app.services.agent_service import (
    CHECKING,
    DELETED,
    FAILED,
    KEPT,
    agent_service,
)

logger = logging.getLogger(__name__)

# 다시 조회에 작업이 남아 있음. 다시 지운다
DERIVED_LEFT = "DERIVED_LEFT"
# 지우지 못한 사본을 다시 지우는 첫 간격과 상한 [제안]
RETRY_FIRST = timedelta(minutes=10)
RETRY_MAX = timedelta(hours=6)
# 이 시간 넘게 남으면 운영 알림(01.02)
ALERT_AFTER = timedelta(hours=24)
# 한 번에 진행하는 사본 수
BATCH = 50

# 감사 ENGINE_STORE_DELETED 의 정리 계기(06.01, Q-302)
STORE_DELETED = "ENGINE_STORE_DELETED"
AFTER_PROCESSING = "AFTER_PROCESSING"
RETENTION = "RETENTION"
SETUP_CHECK = "SETUP_CHECK"
TRIGGERS = (AFTER_PROCESSING, RETENTION, SETUP_CHECK)
CASE_ENTITY = "Case"
SYSTEM_LOGIN = "system"
SYSTEM_REF = "system:engine-cleanup"


def settle() -> timedelta:
    """지운 뒤 다시 조회까지 기다리는 시간. 색인은 매 1분 도는 정리 작업이 지운다"""
    return timedelta(seconds=settings.engine_index_settle_seconds)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _at(text: str | None) -> datetime | None:
    return _aware(datetime.fromisoformat(text)) if text else None


def _next(row: EngineCopy, now: datetime) -> datetime | None:
    if row.state == CHECKING:
        return now + settle()
    if row.state == FAILED:
        factor: int = 2 ** max(row.attempts - 1, 0)
        wait: timedelta = min(RETRY_FIRST * factor, RETRY_MAX)
        return now + wait
    return None


def store(
    db: AsyncSession,
    document_id: int,
    reading_id: int | None,
    records: Iterable[dict[str, Any]],
) -> list[EngineCopy]:
    """agent_service 가 만든 정리 기록을 표에 넣는다. 커밋은 부르는 쪽"""
    rows = []
    for record in records:
        now = _at(record.get("triedAt")) or clock.now()
        row = EngineCopy(
            document_id=document_id,
            reading_id=reading_id,
            file_id=record["fileId"],
            job_ids=list(record.get("jobIds") or []),
            state=record["state"],
            purged_response_ids=list(record.get("purgedResponseIds") or []),
            deleted_at=_at(record.get("deletedAt")),
            code=record.get("code"),
            created_at=_at(record.get("since")) or now,
            tried_at=now,
            attempts=1,
            first_page=record.get("firstPage"),
        )
        row.due_at = _next(row, now)
        db.add(row)
        rows.append(row)
    return rows


def apply_purge(row: EngineCopy, record: dict[str, Any], now: datetime) -> None:
    """다시 지운 결과를 기록에 더한다. 지운 작업 번호는 모은다"""
    row.attempts += 1
    row.tried_at = now
    row.state = record["state"]
    row.code = record.get("code")
    row.purged_response_ids = sorted(
        {*row.purged_response_ids, *(record.get("purgedResponseIds") or [])}
    )
    if row.state == CHECKING:
        row.deleted_at = now
    row.due_at = _next(row, now)


def apply_recheck(row: EngineCopy, found: dict[str, Any], now: datetime) -> None:
    """다시 조회한 결과. 0 이면 끝, 남았으면 다시 지운다, 조회하지 못했으면 기다린다"""
    total = found.get("totalCount")
    if total is None:
        row.code = found.get("code")
        row.due_at = now + settle()
        return
    row.recheck_at = now
    row.recheck_total = int(total)
    if total == 0:
        row.state = DELETED
        row.code = None
        row.due_at = None
        return
    row.state = FAILED
    row.code = DERIVED_LEFT
    row.due_at = _next(row, now)


async def advance(db: AsyncSession, now: datetime | None = None) -> int:
    """할 때가 된 사본을 진행한다. 실패는 다시 지우고 지운 것은 다시 조회한다.
    커밋한다"""
    now = now or clock.now()
    rows = list(
        await db.scalars(
            select(EngineCopy)
            .where(EngineCopy.due_at.is_not(None), EngineCopy.due_at <= now)
            .order_by(EngineCopy.due_at, EngineCopy.id)
            .limit(BATCH)
        )
    )
    if not rows:
        return 0
    redo = [r for r in rows if r.state == FAILED]
    check = [r for r in rows if r.state == CHECKING]
    if redo:
        records = await agent_service.purge([(r.file_id, r.job_ids) for r in redo])
        for row, record in zip(redo, records, strict=True):
            apply_purge(row, record, now)
    if check:
        found = await agent_service.recheck([r.file_id for r in check])
        for row, item in zip(check, found, strict=True):
            apply_recheck(row, item, now)
    await db.commit()
    return len(rows)


async def stale(db: AsyncSession, now: datetime | None = None) -> int:
    """24시간 넘게 지워지지 않은 사본 수(01.02 운영 알림). 질문 기능용으로 남긴
    사본(kept)은 03.08 에서 지우니 세지 않는다"""
    now = now or clock.now()
    count = await db.scalar(
        select(func.count())
        .select_from(EngineCopy)
        .where(
            EngineCopy.state.not_in((DELETED, KEPT)),
            EngineCopy.created_at <= now - ALERT_AFTER,
        )
    )
    return int(count or 0)


async def left(db: AsyncSession) -> int:
    """처리 뒤 정리하지 못한 사본 수: 지우지 못했거나 다시 조회에 남은 것(07.04 ⑥).
    지운 뒤 다시 조회를 기다리는 것은 세지 않는다"""
    count = await db.scalar(
        select(func.count()).select_from(EngineCopy).where(EngineCopy.state == FAILED)
    )
    return int(count or 0)


async def alert(db: AsyncSession, tenant: str, now: datetime | None = None) -> None:
    """남은 사본이 있으면 운영 알림을 연다. 건수만 싣는다(접수번호 · 파일명 없음)"""
    from app.services.console import alerts

    count = await stale(db, now)
    if count == 0:
        # 01.02 해결: 남은 사본이 없어진 것을 확인했다(Q-174)
        if await alerts.settle(db, tenant, alerts.ENGINE_COPY_LEFT, True, now):
            await db.commit()
        return
    if not alerts.needs_raise(
        await alerts.current(db, tenant, alerts.ENGINE_COPY_LEFT)
    ):
        return
    await alerts.raise_alert(
        db, tenant, alerts.ENGINE_COPY_LEFT, alerts.WARNING, [], count=count, now=now
    )
    await db.commit()


async def of_documents(db: AsyncSession, document_ids: list[int]) -> list[EngineCopy]:
    if not document_ids:
        return []
    rows = await db.scalars(
        select(EngineCopy)
        .where(EngineCopy.document_id.in_(document_ids))
        .order_by(EngineCopy.id)
    )
    return list(rows)


async def by_files(db: AsyncSession, file_ids: list[str]) -> list[EngineCopy]:
    if not file_ids:
        return []
    rows = await db.scalars(
        select(EngineCopy)
        .where(EngineCopy.file_id.in_(file_ids))
        .order_by(EngineCopy.id)
    )
    return list(rows)


async def before_rerun(db: AsyncSession, document_id: int) -> None:
    """다시 읽기 전에 그 문서의 지우지 못한 사본을 먼저 지운다(H-5)

    응답 없음으로 끝난 작업이 엔진에서 아직 돌 수 있다. purge_derived 로 지우면 그
    작업도 함께 지워져 같은 문서를 두 번 처리하지 않는다. 지우지 못해도 읽기는
    그대로 낸다(엔진이 받지 못하면 읽기도 실패한다).
    """
    rows = [r for r in await of_documents(db, [document_id]) if r.state == FAILED]
    if not rows:
        return
    now = clock.now()
    records = await agent_service.purge([(r.file_id, r.job_ids) for r in rows])
    for row, record in zip(rows, records, strict=True):
        apply_purge(row, record, now)


async def audit_cases(db: AsyncSession, now: datetime | None = None) -> int:
    """처리 직후 정리를 접수 건마다 ENGINE_STORE_DELETED 한 번 남긴다(Q-302). 커밋

    감사에 넣지 않은 사본이 모두 '삭제 완료'(다시 조회로 남은 작업 0)이고 그 접수 건의
    문서 읽기가 모두 끝났을 때 쓴다. 지우는 중이거나 다시 지우는 사본이 있으면 다음
    바퀴로 미룬다. 질문 기능용으로 남긴 사본(kept)은 넣지 않는다(03.08 이 지운다).
    한 문서를 여러 접수 건이 쓰면 먼저 쓴 접수 건 감사에만 들어간다. 미룬 접수 건이
    많아도 뒤 접수 건이 밀리지 않도록 사본이 아니라 접수 건을 고른다.
    """
    now = now or clock.now()
    fresh = (EngineCopy.audited_at.is_(None), EngineCopy.state == DELETED)
    # 접수 건에 걸리지 않은 사본(문서를 지운 뒤 등)은 감사 없이 넘긴다
    owned = exists().where(CaseDocument.document_id == EngineCopy.document_id)
    for row in await db.scalars(select(EngineCopy).where(*fresh, ~owned)):
        row.audited_at = now
    case_ids = set(
        await db.scalars(
            select(CaseDocument.case_id)
            .join(EngineCopy, EngineCopy.document_id == CaseDocument.document_id)
            .where(*fresh)
            .distinct()
        )
    )
    written = 0
    for case_id in sorted(case_ids):
        if await _audit_case(db, case_id, now):
            written += 1
    await db.commit()
    return written


async def _audit_case(db: AsyncSession, case_id: int, now: datetime) -> bool:
    documents = [
        d
        for d in await db.scalars(
            select(CaseDocument.document_id).where(CaseDocument.case_id == case_id)
        )
        if d is not None
    ]
    copies = list(
        await db.scalars(
            select(EngineCopy).where(
                EngineCopy.document_id.in_(documents),
                EngineCopy.audited_at.is_(None),
                EngineCopy.state != KEPT,
            )
        )
    )
    if not copies or any(c.state != DELETED for c in copies):
        return False
    busy = await db.scalar(
        select(func.count())
        .select_from(DocumentReading)
        .where(
            DocumentReading.document_id.in_(documents),
            DocumentReading.status.in_((ReadingStatus.QUEUED, ReadingStatus.RUNNING)),
        )
    )
    case = await db.get(Case, case_id)
    if busy or case is None:
        return False
    audit_log.record(
        db,
        audit_log.UPDATE,
        case.public_id,
        actor=SYSTEM_LOGIN,
        entity=CASE_ENTITY,
        principal_ref=SYSTEM_REF,
        detail={
            "event": STORE_DELETED,
            "cleanupTrigger": AFTER_PROCESSING,
            "result": "DELETED",
            "purgedResponseIds": sorted(
                {p for c in copies for p in c.purged_response_ids}
            ),
            "recheckRemaining": sum(c.recheck_total or 0 for c in copies),
        },
    )
    for row in copies:
        row.audited_at = now
    return True
