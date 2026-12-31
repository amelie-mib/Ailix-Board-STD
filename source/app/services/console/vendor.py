"""외부 지원 건별 임시 계정 (ADM 08.06a)

상시 외부 지원 계정은 두지 않는다. 지원 건마다 소속을 밝혀 요청하고, 지정한 보안담당자가
승인하면 유효 시간 안에서만 쓰는 계정이 생긴다(요청 → 승인 → 사용 중 → 만료 / 회수).
허용 메뉴의 조회 화면만 열고, 쓰기 · 내려받기 · 환자 데이터 경로는 없다. 모든 행위는
행위자 유형 '외부 지원'과 소속으로 감사에 남는다(TEST-ADM-VENDOR-01).
"""

import re
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import VendorAccount
from app.services import audit_log
from app.services.console import notices, roles
from app.services.console import sessions as console_sessions

REQUESTED, ACTIVE, EXPIRED, REVOKED, REJECTED = (
    "REQUESTED",
    "ACTIVE",
    "EXPIRED",
    "REVOKED",
    "REJECTED",
)
# 화면에 보이는 상태: 승인 대기 · 승인(시작 전) · 사용 중 · 만료 · 회수 · 승인 거절
APPROVED, IN_USE = "APPROVED", "IN_USE"
# ⑤ 허용 메뉴. 공지와 계정 발급은 빼고(08.06a ⑤),
# 시스템 운영(07)은 묶음 10 이후 화면이 생긴다
HEALTH, BACKUP, INSTALL, INCIDENTS, BUNDLES = (
    "HEALTH",
    "BACKUP",
    "INSTALL",
    "INCIDENTS",
    "BUNDLES",
)
MENUS = (HEALTH, BACKUP, INSTALL, INCIDENTS, BUNDLES)
# 외부 지원이 열 수 있는 조회 화면(메뉴 키, 주소)
SCREENS: dict[str, tuple[str, str]] = {
    HEALTH: ("health", "/console/health"),
    BACKUP: ("system", "/console/system/backups"),
    INSTALL: ("system", "/console/system/setup"),
    INCIDENTS: ("support", "/console/support"),
    BUNDLES: ("support", "/console/support/bundles"),
}
SUBJECT_PREFIX = "vendor-"
LOGIN = re.compile(r"^ext-(\d{1,9})$")
REF = re.compile(r"^AP-(\d{1,9})$")
ENTITY = "VendorAccount"
# 06.01 행위자 유형 '외부 지원'
ACTOR_TYPE = "EXTERNAL"


def label(seq: int) -> str:
    return f"AP-{seq:03d}"


def login_of(seq: int) -> str:
    return f"ext-{seq:03d}"


def parse(ref: str) -> int | None:
    found = REF.match(ref.strip().upper())
    return int(found.group(1)) if found else None


def is_login(text: str) -> bool:
    return bool(LOGIN.match(text.strip().casefold()))


def subject_of(acc: VendorAccount) -> str:
    return f"{SUBJECT_PREFIX}{acc.id}"


def is_subject(subject: str) -> bool:
    return subject.startswith(SUBJECT_PREFIX)


def principal(tenant: str, subject: str) -> str:
    return f"vendor:{tenant}:{subject}"


def aware(value: datetime | None) -> datetime | None:
    return notices.utc(value)


def shown(acc: VendorAccount, now: datetime) -> str:
    if acc.state != ACTIVE:
        return acc.state
    start, end = aware(acc.starts_at), aware(acc.expires_at)
    assert start is not None and end is not None
    if end <= now:
        return EXPIRED
    return APPROVED if now < start else IN_USE


def usable(acc: VendorAccount, now: datetime) -> bool:
    return shown(acc, now) == IN_USE


def password() -> str:
    """승인 때 한 번 보이는 임시 비밀번호. 사람이 옮겨 적기 쉽게 네 칸으로 나눈다"""
    raw = secrets.token_urlsafe(18).replace("-", "x").replace("_", "y")
    return "-".join(raw[i : i + 6] for i in range(0, 24, 6))


async def find(db: AsyncSession, tenant: str, ref: str) -> VendorAccount | None:
    seq = parse(ref)
    if seq is None:
        return None
    found: VendorAccount | None = await db.scalar(
        select(VendorAccount).where(
            VendorAccount.tenant == tenant, VendorAccount.seq == seq
        )
    )
    return found


async def by_login(db: AsyncSession, tenant: str, login: str) -> VendorAccount | None:
    found: VendorAccount | None = await db.scalar(
        select(VendorAccount)
        .where(
            VendorAccount.tenant == tenant,
            VendorAccount.login == login.strip().casefold(),
        )
        .with_for_update()
    )
    return found


async def by_subject(
    db: AsyncSession, tenant: str, subject: str
) -> VendorAccount | None:
    if not is_subject(subject):
        return None
    found: VendorAccount | None = await db.scalar(
        select(VendorAccount).where(
            VendorAccount.tenant == tenant,
            VendorAccount.id == subject[len(SUBJECT_PREFIX) :],
        )
    )
    return found


def record(
    db: AsyncSession,
    tenant: str,
    acc: VendorAccount,
    event: str,
    action: str,
    *,
    actor: str,
    principal_ref: str | None,
    **detail: object,
) -> None:
    """계정 생애 기록. 비밀번호와 지원 내용 문장은 남기지 않는다"""
    audit_log.record(
        db,
        action,
        acc.id,
        actor=actor,
        entity=ENTITY,
        detail={
            "event": event,
            "tenant": tenant,
            "accountRef": label(acc.seq),
            "ticketRef": acc.ticket_ref,
            "org": acc.affiliation,
            "allowedMenus": list(acc.allowed_menus),
            **detail,
        },
        principal_ref=principal_ref,
    )


async def expire_due(db: AsyncSession, tenant: str, now: datetime) -> int:
    """유효 시간이 지난 계정을 만료로 바꾸고 세션을 끝낸다
    (EVT-VENDOR-ACCOUNT-EXPIRED)"""
    rows = list(
        await db.scalars(
            select(VendorAccount).where(
                VendorAccount.tenant == tenant,
                VendorAccount.state == ACTIVE,
                VendorAccount.expires_at <= now,
            )
        )
    )
    for acc in rows:
        acc.state = EXPIRED
        acc.ended_at = aware(acc.expires_at)
        acc.version += 1
        acc.updated_at = now
        await console_sessions.end_for(db, tenant, subject_of(acc))
        record(
            db,
            tenant,
            acc,
            "EVT-VENDOR-ACCOUNT-EXPIRED",
            audit_log.UPDATE,
            actor="system",
            principal_ref=None,
        )
    return len(rows)


def action(
    db: AsyncSession,
    tenant: str,
    subject: str,
    login: str,
    affiliation: str,
    *,
    method: str,
    path: str,
    menu: str | None,
    allowed: bool,
) -> None:
    """외부 지원 계정의 모든 요청(화면과 API). 주소는 경로 틀만(조회 조건 없음)"""
    audit_log.record(
        db,
        audit_log.READ,
        subject,
        actor=login,
        entity=ENTITY,
        detail={
            "event": "EXTERNAL_ACTION" if allowed else "EXTERNAL_ACTION_DENIED",
            "tenant": tenant,
            "actorType": ACTOR_TYPE,
            "org": affiliation,
            "method": method,
            "path": path,
            "menu": menu,
        },
        principal_ref=principal(tenant, subject),
    )


def menu(menus: frozenset[str]) -> list[dict[str, str]]:
    """외부 지원 계정의 왼쪽 메뉴: 허용 메뉴 중 화면이 있는 것만(운영콘솔 메뉴 순서)"""
    items: list[dict[str, str]] = []
    for key, _ in roles.MENU:
        href = next(
            (path for m, (k, path) in SCREENS.items() if k == key and m in menus),
            None,
        )
        if href is not None:
            items.append({"key": key, "href": href})
    return items


def first_screen(menus: frozenset[str]) -> str | None:
    items = menu(menus)
    return items[0]["href"] if items else None


def view(
    acc: VendorAccount, now: datetime, names: dict[str, str] | None = None
) -> dict[str, Any]:
    names = names or {}
    return {
        "accountRef": label(acc.seq),
        "ticketRef": acc.ticket_ref,
        "affiliation": acc.affiliation,
        "purpose": acc.purpose,
        "allowedMenus": list(acc.allowed_menus),
        "startsAt": notices.stamp(acc.starts_at),
        "expiresAt": notices.stamp(acc.expires_at),
        "startLocal": notices.local(notices.stamp(acc.starts_at)),
        "expiresLocal": notices.local(notices.stamp(acc.expires_at)),
        "state": shown(acc, now),
        "approver": {
            "subject": acc.approver_subject,
            "name": names.get(acc.approver_subject),
        },
        "requestedBy": acc.requested_name,
        "requestedAt": notices.stamp(acc.created_at),
        "decidedBy": acc.decided_name,
        "decidedAt": notices.stamp(acc.decided_at),
        "rejectReason": acc.reject_reason,
        "revokedBy": acc.revoked_name,
        "endedAt": notices.stamp(acc.ended_at),
        "loginId": acc.login,
        "lastLoginAt": notices.stamp(acc.last_login_at),
        "version": acc.version,
    }
