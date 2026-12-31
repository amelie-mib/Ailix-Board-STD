"""2인 승인 병원 설정(ADM 03.10 ⑮)의 켜기 · 끄기 · 유예 (02.04 명세, 12-21 PO)

값은 03.10 설정 묶음(`settings.SESSION`)의 `twoPersonApproval` 이다. 켜면 적용 즉시
켜지고, 끄면 적용한 때부터 유예(MEDIUP_TWO_PERSON_OFF_DAYS) 뒤에 꺼진다. 유예 동안
묶음의 값은 '사용' 그대로 두고 끝나는 때만 `settings.TWO_PERSON_OFF` 행에 적는다.
그 시각이 지났는지는 읽을 때마다 견주므로(`settings.applied`) 워커가 늦게 돌아도 판정은
바르다. 워커는 지난 유예를 묶음 값에 옮기고 감사 기록을 남긴다(`expire`).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import AppException
from app.models.audit_events import AuditEvent
from app.models.console import HospitalPolicyState, HospitalSetting
from app.models.local_account import LocalAccount
from app.services import audit_log, clock
from app.services.console import accounts, roles
from app.services.console import settings as store
from app.services.mediup import local_credentials as local

ENTITY = "HospitalPolicy"
EVENT = "EVT-TWO-PERSON"
ON, OFF_SCHEDULED, OFF_APPLIED, OFF_CANCELLED = (
    "ON",
    "OFF_SCHEDULED",
    "OFF_APPLIED",
    "OFF_CANCELLED",
)
SYSTEM_ACTOR = ("system", "system:policy")
MIN_MANAGERS = 2


def grace() -> timedelta:
    return timedelta(days=settings.mediup_two_person_off_days)


def few_managers() -> AppException:
    return AppException(
        "TWO_PERSON_MANAGERS",
        "정책관리자가 2명 이상이어야 2인 승인을 켤 수 있습니다.",
        422,
    )


async def managers(db: AsyncSession, tenant: str) -> list[LocalAccount]:
    """지금 쓸 수 있는 정책관리자 계정(사용 중, 기한 안, 정지 아님)"""
    controls = await accounts.controls(db, tenant)
    rows = await db.scalars(
        select(LocalAccount).where(
            LocalAccount.tenant == tenant, LocalAccount.state == "active"
        )
    )
    out = []
    for row in rows:
        control = controls.get(accounts.reference(row))
        if (
            roles.POLICY in (row.ops_roles or [])
            and local.current(row.expires_at)
            and not (control is not None and control.suspended)
        ):
            out.append(row)
    return out


async def lock(db: AsyncSession, tenant: str) -> None:
    """설정 적용과 자동 완전 삭제가 같은 행을 잠가 차례로 돈다"""
    await db.scalar(
        select(HospitalPolicyState)
        .where(HospitalPolicyState.tenant == tenant)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def audit(
    db: AsyncSession, tenant: str, actor: tuple[str, str], stage: str, **detail: Any
) -> None:
    login, ref = actor
    audit_log.record(
        db,
        audit_log.UPDATE,
        tenant,
        actor=login,
        entity=ENTITY,
        detail={"event": EVENT, "stage": stage, **detail},
        principal_ref=ref,
    )


async def expire(db: AsyncSession, tenant: str) -> bool:
    """유예가 끝난 끄기를 병원 설정 값에 옮긴다. 커밋은 부르는 쪽"""
    row = await store.applied_row(db, tenant, store.TWO_PERSON_OFF)
    if row is None:
        return False
    await lock(db, tenant)
    row = await db.get(
        HospitalSetting, (tenant, store.TWO_PERSON_OFF), populate_existing=True
    )
    off_at = store.off_at(row.value) if row is not None else None
    if row is None or off_at is None or off_at > clock.now():
        return False
    value = await store.applied_row(db, tenant, store.SESSION)
    if value is not None:
        value.value = {**(value.value or {}), store.TWO_PERSON: False}
        # 유예 전에 연 03.10 이 옛 값('사용')으로 저장하지 못하게 한다
        value.version += 1
    audit(
        db,
        tenant,
        SYSTEM_ACTOR,
        OFF_APPLIED,
        offAt=off_at.isoformat(),
        requestedBy=row.applied_by,
    )
    await db.delete(row)
    await db.flush()
    store.invalidate(tenant)
    return True


async def settle(
    db: AsyncSession,
    tenant: str,
    actor: tuple[str, str],
    before: store.Applied,
    wanted: bool,
    version: str | None,
) -> None:
    """03.05a 가 03.10 묶음을 적용한 바로 뒤에 부른다. 커밋은 부르는 쪽"""
    row = await store.applied_row(db, tenant, store.SESSION)
    if row is None:
        return
    # 다른 항목만 바꿔도 지금 값을 적어 둔다. 그 뒤로는 설치 값을 보지 않는다
    row.value = {**row.value, store.TWO_PERSON: before.two_person or wanted}
    if wanted and not before.two_person:
        audit(db, tenant, actor, ON, version=version)
    elif before.two_person and not wanted and before.two_person_off is None:
        now = clock.now()
        off_at = now + grace()
        db.add(
            HospitalSetting(
                tenant=tenant,
                name=store.TWO_PERSON_OFF,
                value={"offAt": off_at.isoformat(), "version": version},
                version=1,
                applied_at=now,
                applied_by=actor[1],
            )
        )
        audit(
            db, tenant, actor, OFF_SCHEDULED, version=version, offAt=off_at.isoformat()
        )
    store.invalidate(tenant)


async def cancel(db: AsyncSession, tenant: str, actor: tuple[str, str]) -> None:
    """유예 중인 끄기를 거둔다. 2인 승인은 켜진 그대로다. 커밋은 부르는 쪽"""
    await lock(db, tenant)
    found = await store.applied(db, tenant, fresh=True)
    row = await store.applied_row(db, tenant, store.TWO_PERSON_OFF)
    if row is None or found.two_person_off is None:
        raise AppException(
            "TWO_PERSON_OFF_NOT_SCHEDULED",
            "취소할 2인 승인 끄기가 없습니다. 화면을 다시 불러와 주세요.",
            409,
        )
    audit(
        db,
        tenant,
        actor,
        OFF_CANCELLED,
        offAt=found.two_person_off.isoformat(),
        requestedBy=row.applied_by,
    )
    await db.delete(row)
    await db.flush()
    store.invalidate(tenant)


# ---------------------------------------------------------------- 혼자 실행한 건

POLICY_RUN, PURGE_RUN, RESTORE_RUN = "POLICY", "PURGE", "RESTORE"
SOLO_EVENTS = {
    "EVT-POL-APPLY": POLICY_RUN,
    "PURGE_EXECUTED": PURGE_RUN,
    "EVT-RESTORE-RUN": RESTORE_RUN,
}


@dataclass(frozen=True)
class Solo:
    """2인 승인을 끈 동안 혼자 실행한 기록(02.04). 03.08 월간 확인이 보인다"""

    at: datetime
    kind: str
    ref: str
    executor: str
    reason: str | None


def month_range(month: str, zone: ZoneInfo) -> tuple[datetime, datetime]:
    year, number = int(month[:4]), int(month[5:])
    start = datetime(year, number, 1, tzinfo=zone)
    after = datetime(year + number // 12, number % 12 + 1, 1, tzinfo=zone)
    return start.astimezone(UTC), after.astimezone(UTC)


async def solo_runs(db: AsyncSession, tenant: str, month: str) -> list[Solo]:
    start, end = month_range(month, clock.zone())
    rows = await db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.at >= start,
            AuditEvent.at < end,
            AuditEvent.detail["event"].as_string().in_(list(SOLO_EVENTS)),
        )
        .order_by(AuditEvent.at, AuditEvent.id)
    )
    out = []
    for row in rows:
        detail = row.detail or {}
        executor = str(detail.get("executor") or "")
        # 자동 완전 삭제는 사람이 실행한 건이 아니다. 실행자는 참조로 병원을 가른다
        if detail.get("twoPerson") is not False or not executor.startswith(
            f"operator:{tenant}:"
        ):
            continue
        out.append(
            Solo(
                at=clock.aware(row.at),
                kind=SOLO_EVENTS[str(detail["event"])],
                ref=str(detail.get("version") or detail.get("jobRef") or row.entity_id),
                executor=executor,
                reason=detail.get("reason"),
            )
        )
    return out
