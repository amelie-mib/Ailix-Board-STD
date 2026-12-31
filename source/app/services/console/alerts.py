"""운영 알림(ADM 01.02 알림 상세와 조치 이력)

같은 원인(code)이 열려 있으면 새 알림 대신 그 알림에 이벤트를 더한다.

상태(PO 결정 Q-174): 진행 중 → 조치 중(담당 지정) → 해결 → 종료. 해결은 알림 조건이
풀린 것을 시스템이 확인했을 때만 자동으로(시각은 상태 변경 이벤트), 종료는 해결 뒤 30분
안에 재발이 없으면 자동으로 바뀐다. 30분 안에 재발하면 같은 알림을 진행 중으로 되돌린다.
조건을 재지 못하면(값을 읽지 못함, 기준이 없어짐) 해결로 바꾸지 않는다(TEST-ADM-AL-01).
01.02 에는 원인 입력과 해결 버튼이 없다. 원인은 08.01 장애 기록을 이 알림 번호에 이어
적고, `cause` 에는 이어진 장애 기록 번호(INC-n)를 둔다. 비면 '원인 확인 전'.
"""

import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import OpsAlert, OpsAlertEvent
from app.services import audit_log, clock

logger = logging.getLogger(__name__)

WARNING, CRITICAL = "WARNING", "CRITICAL"
LEVELS = (WARNING, CRITICAL)
OPEN, ACTING, RESOLVED, CLOSED = "OPEN", "ACTING", "RESOLVED", "CLOSED"
ACTIVE = (OPEN, ACTING)
# 종료 전(해결 포함). 같은 원인이 다시 나면 이 알림으로 모은다
CURRENT = (OPEN, ACTING, RESOLVED)
# 해결 뒤 재발이 없으면 종료하는 시간(PO 결정 Q-174)
CLOSE_AFTER = timedelta(minutes=30)
# 이벤트 종류(⑤). LINKED 는 08.01 장애 기록을 이 알림에 이음(결과 칸 INC-n)
RAISED, RECURRED, ASSIGNED, NOTE, STATUS, LINKED = (
    "RAISED",
    "RECURRED",
    "ASSIGNED",
    "NOTE",
    "STATUS",
    "LINKED",
)
# 시스템이 바꾼 상태의 감사 주체
SYSTEM = "system"
# 의료진 이용 영향(③)
DELAY, READ, QUESTION = "DELAY", "READ", "QUESTION"
# 알림 원인 코드. 01.01 '밤사이 처리 마감 시각(03.09 ⑧)이 지나도 처리 중이 남으면 운영
# 알림 생성(05.04)'
CUTOFF_PROCESSING = "CUTOFF_PROCESSING"
# 엔진 사본을 24시간 넘게 지우지 못함(AI 엔진사 3차 회신 3-1). 건수만 싣는다
ENGINE_COPY_LEFT = "ENGINE_COPY_LEFT"
# 결과 칸: 담당 지정 전 '미조치'
PENDING = "PENDING"
REF = re.compile(r"^ALT-(\d{1,9})$")


def label(seq: int) -> str:
    return f"ALT-{seq:03d}"


def parse(ref: str) -> int | None:
    found = REF.match(ref.strip().upper())
    return int(found.group(1)) if found else None


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def add_event(
    db: AsyncSession,
    alert: OpsAlert,
    event: str,
    now: datetime,
    *,
    result: str | None = None,
    count: int | None = None,
    actor_ref: str | None = None,
    note: str | None = None,
) -> OpsAlertEvent:
    row = OpsAlertEvent(
        id=str(uuid4()),
        alert_id=alert.id,
        at=now,
        event=event,
        result=result,
        count=count,
        actor_ref=actor_ref,
        note=note,
    )
    db.add(row)
    return row


async def active(db: AsyncSession, tenant: str, code: str) -> OpsAlert | None:
    found: OpsAlert | None = await db.scalar(
        select(OpsAlert).where(
            OpsAlert.tenant == tenant,
            OpsAlert.code == code,
            OpsAlert.status.in_(ACTIVE),
        )
    )
    return found


async def latest(db: AsyncSession, tenant: str) -> str | None:
    """05.01 [운영 알림 보기]가 여는 알림: 종료 전 알림이 먼저, 그 안에서 최신"""
    seq = await db.scalar(
        select(OpsAlert.seq)
        .where(OpsAlert.tenant == tenant)
        .order_by(OpsAlert.status.in_(CURRENT).desc(), OpsAlert.seq.desc())
        .limit(1)
    )
    return label(seq) if seq is not None else None


async def current(db: AsyncSession, tenant: str, code: str) -> OpsAlert | None:
    """종료 전(해결 포함) 같은 원인의 알림"""
    found: OpsAlert | None = await db.scalar(
        select(OpsAlert)
        .where(
            OpsAlert.tenant == tenant,
            OpsAlert.code == code,
            OpsAlert.status.in_(CURRENT),
        )
        .order_by(OpsAlert.seq.desc())
        .limit(1)
    )
    return found


def needs_raise(found: OpsAlert | None) -> bool:
    """규칙이 다시 알려야 하는지: 없거나 해결된 알림(재발로 되돌림)"""
    return found is None or found.status == RESOLVED


def _status(
    db: AsyncSession, alert: OpsAlert, after: str, now: datetime, reason: str
) -> None:
    """시스템이 바꾼 상태: 이벤트와 감사 ALERT_STATUS_CHANGED(주체 system)"""
    before = alert.status
    alert.status = after
    alert.version += 1
    add_event(db, alert, STATUS, now, result=after)
    ref = label(alert.seq)
    audit_log.record(
        db,
        audit_log.UPDATE,
        ref,
        actor=SYSTEM,
        entity="ConsoleAccount",
        detail={
            "event": "ALERT_STATUS_CHANGED",
            "alert": ref,
            "before": before,
            "after": after,
            "reason": reason,
        },
        principal_ref=None,
    )


async def settle(
    db: AsyncSession,
    tenant: str,
    code: str,
    cleared: bool | None,
    now: datetime | None = None,
) -> OpsAlert | None:
    """조건을 다시 쟀다. 풀린 것을 확인했을 때(True)만 진행 중 · 조치 중을 해결로.
    재지 못했으면(None) 그대로 둔다. 커밋은 부르는 쪽"""
    if cleared is not True:
        return None
    found = await active(db, tenant, code)
    if found is None:
        return None
    _status(db, found, RESOLVED, (now or clock.now()).astimezone(UTC), "CLEARED")
    return found


async def resolved_at(db: AsyncSession, alert: OpsAlert) -> datetime | None:
    """마지막으로 해결로 바뀐 시각"""
    found = await db.scalar(
        select(func.max(OpsAlertEvent.at)).where(
            OpsAlertEvent.alert_id == alert.id,
            OpsAlertEvent.event == STATUS,
            OpsAlertEvent.result == RESOLVED,
        )
    )
    return aware(found) if found else None


async def close_due(
    db: AsyncSession, tenant: str, now: datetime | None = None
) -> list[OpsAlert]:
    """해결 뒤 30분 안에 재발이 없으면 종료. 커밋은 부르는 쪽"""
    now = (now or clock.now()).astimezone(UTC)
    closed = []
    rows = await db.scalars(
        select(OpsAlert).where(OpsAlert.tenant == tenant, OpsAlert.status == RESOLVED)
    )
    for alert in list(rows):
        at = await resolved_at(db, alert)
        if at is not None and now - at >= CLOSE_AFTER:
            _status(db, alert, CLOSED, now, "NO_RECURRENCE")
            closed.append(alert)
    return closed


async def raise_alert(
    db: AsyncSession,
    tenant: str,
    code: str,
    level: str,
    impact: list[str],
    *,
    count: int | None = None,
    now: datetime | None = None,
) -> OpsAlert:
    """알림을 만들거나, 같은 원인이 종료 전이면 그 알림에 '재발' 이벤트를 더한다.

    진행 중 · 조치 중 재발은 담당 지정의 버전을 올리지 않는다(사람이 바꾼 것이 아니라
    409 가 아니다). 해결 상태(종료 전 30분)에서 재발하면 진행 중으로 되돌린다.
    수준은 올라가기만 한다. 커밋은 부르는 쪽.
    """
    # SQLite 는 시간대 오프셋을 버리고 저장한다. 늘 UTC 로 둔다
    now = (now or clock.now()).astimezone(UTC)
    found = await current(db, tenant, code)
    if found is not None:
        found.last_at = now
        if level == CRITICAL:
            found.level = CRITICAL
        found.impact = sorted({*found.impact, *impact})
        add_event(db, found, RECURRED, now, count=count)
        if found.status == RESOLVED:
            _status(db, found, OPEN, now, "RECURRED")
        return found
    seq = (
        await db.scalar(select(func.max(OpsAlert.seq)).where(OpsAlert.tenant == tenant))
        or 0
    ) + 1
    alert = OpsAlert(
        id=str(uuid4()),
        tenant=tenant,
        seq=seq,
        code=code,
        level=level,
        status=OPEN,
        cause=None,
        impact=sorted(set(impact)),
        assignee_ref=None,
        version=1,
        first_at=now,
        last_at=now,
    )
    db.add(alert)
    add_event(db, alert, RAISED, now, result=PENDING, count=count)
    return alert


async def open_alerts(db: AsyncSession, tenant: str) -> list[OpsAlert]:
    rows = await db.scalars(
        select(OpsAlert)
        .where(OpsAlert.tenant == tenant, OpsAlert.status.in_(ACTIVE))
        .order_by(OpsAlert.seq)
    )
    return list(rows)


async def by_ref(db: AsyncSession, tenant: str, ref: str) -> OpsAlert | None:
    seq = parse(ref)
    if seq is None:
        return None
    found: OpsAlert | None = await db.scalar(
        select(OpsAlert).where(OpsAlert.tenant == tenant, OpsAlert.seq == seq)
    )
    return found


# 같은 시각에 함께 남는 이벤트(담당 지정 → 상태 변경 → 메모)의 순서
_ORDER = {RAISED: 0, RECURRED: 1, ASSIGNED: 2, STATUS: 3, NOTE: 4, LINKED: 5}


async def events_of(db: AsyncSession, alert: OpsAlert) -> list[OpsAlertEvent]:
    """시각 순(최신이 아래)"""
    rows = await db.scalars(
        select(OpsAlertEvent).where(OpsAlertEvent.alert_id == alert.id)
    )
    return sorted(rows, key=lambda e: (aware(e.at), _ORDER.get(e.event, 9)))


# ---------------------------------------------------------------- 규칙


@dataclass
class _Checked:
    at: float | None = None


_checked: dict[str, _Checked] = {}
# 규칙을 마지막으로 확인한 결과(병원마다). 실패하면 화면이 마지막 수집 시각과
# '확인 불가'를 보인다(01.02 예외 '알림 수집 실패')
_collected: dict[str, tuple[bool, datetime | None]] = {}


def collection(tenant: str) -> dict[str, object]:
    ok, at = _collected.get(tenant, (True, None))
    return {"ok": ok, "lastAt": at.isoformat(timespec="seconds") if at else None}


def _collected_ok(tenant: str, now: datetime) -> None:
    _collected[tenant] = (True, now)


def _collected_failed(tenant: str) -> None:
    _collected[tenant] = (False, _collected.get(tenant, (True, None))[1])


def _due(tenant: str) -> bool:
    last = _checked.setdefault(tenant, _Checked())
    now = time.monotonic()
    if (
        last.at is not None
        and now - last.at < settings.mediup_console_alert_check_seconds
    ):
        return False
    last.at = now
    return True


async def check_rules(
    db: AsyncSession, tenant: str, now: datetime | None = None, *, force: bool = False
) -> OpsAlert | None:
    """밤사이 처리 마감 시각이 지났는데 오늘 진료 예정 건이 처리 중이면 알림을 낸다.

    하루에 한 번만 더한다. 자동 인입을 쓰지 않는 병원은 마감 시각이 없다. 열린 알림이
    있으면 마감 전에도 처리 중 건수를 다시 재고, 0 이면 해결로 바꾼다. 커밋한다.
    """
    if not force and not _due(tenant):
        return None
    from app.services.console import intake, overview

    now = (now or clock.now()).astimezone(UTC)
    config = await intake.applied(db, tenant)
    if not config.auto:
        # 자동 인입을 끄면 조건을 잴 수 없다. 열린 알림은 그대로 둔다
        _collected_ok(tenant, now)
        return None
    local = now.astimezone(clock.zone())
    hour, minute = (int(x) for x in config.cutoff.split(":"))
    before_cutoff = (local.hour, local.minute) < (hour, minute)
    found = await current(db, tenant, CUTOFF_PROCESSING)
    if before_cutoff and (found is None or found.status not in ACTIVE):
        _collected_ok(tenant, now)
        return None
    try:
        ready = await overview.readiness(db, tenant)
    except Exception:  # noqa: BLE001
        logger.exception("운영 알림 규칙 확인 실패: tenant=%s", tenant)
        ready = None
    if ready is None:
        _collected_failed(tenant)
        return None
    _collected_ok(tenant, now)
    if ready.processing == 0:
        if await settle(db, tenant, CUTOFF_PROCESSING, True, now):
            await db.commit()
        return None
    if before_cutoff:
        return None
    if (
        found is not None
        and found.status in ACTIVE
        and aware(found.last_at).astimezone(clock.zone()).date() == local.date()
    ):
        return None
    alert = await raise_alert(
        db,
        tenant,
        CUTOFF_PROCESSING,
        WARNING,
        [DELAY],
        count=ready.processing,
        now=now,
    )
    await db.commit()
    return alert
