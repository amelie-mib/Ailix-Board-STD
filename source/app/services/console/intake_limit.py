"""새 접수 제한 신호 (ADM 05.03 '새 접수 제한 신호', 12-14 PO 결정 D-01)

운영콘솔이 사유마다 켜고 끈다. 라이선스 만료(05.03), 운영 작업 중(07.07 ②),
저장 공간 부족(05.04 ⑬). 의료진 화면은 의료진 서비스가 만드는 API-CLN-INTAKE-STATUS 로
`status()` 를 읽어 보인다. 열람, 검토, 승인, 복사는 제한하지 않는다.

시작과 끝은 INTAKE_LIMIT_STARTED · INTAKE_LIMIT_ENDED(사유)로 감사 기록에 남는다.
커밋은 부르는 쪽이 한다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import IntakeLimit
from app.services import audit_log, clock

LICENSE_EXPIRED, MAINTENANCE, STORAGE_FULL = (
    "LICENSE_EXPIRED",
    "MAINTENANCE",
    "STORAGE_FULL",
)
# 사유가 겹치면 이 순서로 하나만 내려 준다 [제안]
REASONS = (LICENSE_EXPIRED, MAINTENANCE, STORAGE_FULL)
INTAKE, REPROCESS, REGENERATE, CHAT = "intake", "reprocess", "regenerate", "chat"
# 저장 공간 부족에는 질문을 제한하지 않는다(05.04 ⑬)
SCOPES = {
    LICENSE_EXPIRED: (INTAKE, REPROCESS, REGENERATE, CHAT),
    MAINTENANCE: (INTAKE, REPROCESS, REGENERATE, CHAT),
    STORAGE_FULL: (INTAKE, REPROCESS, REGENERATE),
}
ENTITY = "IntakeLimit"


@dataclass(frozen=True)
class NewProcessing:
    """API-CLN-INTAKE-STATUS 의 newProcessing"""

    allowed: bool
    reason: str | None
    limited_scopes: tuple[str, ...]
    since: datetime | None

    def limits(self, scope: str) -> bool:
        return scope in self.limited_scopes

    def view(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "limitedScopes": list(self.limited_scopes),
            "since": self.since.isoformat() if self.since else None,
        }


OPEN = NewProcessing(allowed=True, reason=None, limited_scopes=(), since=None)


async def status(db: AsyncSession, tenant: str) -> NewProcessing:
    rows = {
        r.reason: r
        for r in await db.scalars(
            select(IntakeLimit).where(IntakeLimit.tenant == tenant)
        )
    }
    for reason in REASONS:
        row = rows.get(reason)
        if row is not None:
            return NewProcessing(
                allowed=False,
                reason=reason,
                limited_scopes=SCOPES[reason],
                since=row.since.replace(tzinfo=UTC),
            )
    return OPEN


def _record(
    db: AsyncSession, tenant: str, event: str, reason: str, actor: str | None
) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        tenant,
        actor=actor or "system",
        entity=ENTITY,
        detail={"event": event, "reason": reason},
        principal_ref=actor,
    )


async def _hold(
    db: AsyncSession, tenant: str, paused: bool, operation: str | None
) -> None:
    """07.07 운영 작업(MAINTENANCE) 동안 엔진으로 보내기를 멈추고 끝나면 다시 보낸다

    ADM 04.04: 화면에는 멈추는 버튼이 없다. 대기열 문(`mediup_reading_queue`)을 여닫고
    QUEUE_HOLD · QUEUE_RESUME 을 시스템 행위자로 남긴다.
    """
    from app.services.mediup import reading_queue

    gate = await reading_queue.lock(db)
    if gate.paused == paused:
        return
    gate.paused = paused
    gate.revision += 1
    audit_log.record(
        db,
        audit_log.UPDATE,
        tenant,
        actor="system",
        entity=ENTITY,
        detail={
            "event": "QUEUE_HOLD" if paused else "QUEUE_RESUME",
            "reason": MAINTENANCE,
            "operation": operation,
        },
        principal_ref=None,
    )


async def start(
    db: AsyncSession,
    tenant: str,
    reason: str,
    *,
    actor: str | None = None,
    operation: str | None = None,
) -> bool:
    """제한을 켠다. 이미 켜져 있으면 아무것도 하지 않고 False

    operation: 07.07 운영 작업 번호(MAINTENANCE 일 때 대기열 감사 기록에 남김)
    """
    if reason not in SCOPES:
        raise ValueError(reason)
    if await db.get(IntakeLimit, (tenant, reason)) is not None:
        return False
    db.add(
        IntakeLimit(tenant=tenant, reason=reason, since=clock.now(), started_by=actor)
    )
    _record(db, tenant, "INTAKE_LIMIT_STARTED", reason, actor)
    if reason == MAINTENANCE:
        await _hold(db, tenant, True, operation)
    return True


async def end(
    db: AsyncSession,
    tenant: str,
    reason: str,
    *,
    actor: str | None = None,
    operation: str | None = None,
) -> bool:
    """제한을 끈다. 켜져 있지 않았으면 False"""
    if reason not in SCOPES:
        raise ValueError(reason)
    gone = await db.scalar(
        delete(IntakeLimit)
        .where(IntakeLimit.tenant == tenant, IntakeLimit.reason == reason)
        .returning(IntakeLimit.reason)
    )
    if gone is None:
        return False
    _record(db, tenant, "INTAKE_LIMIT_ENDED", reason, actor)
    if reason == MAINTENANCE:
        await _hold(db, tenant, False, operation)
        from app.services import worker

        # 끝나면 대기 순서대로 다시 보낸다(작업자는 대기 중인 읽기를 차례로 집는다)
        worker.wake()
    return True
