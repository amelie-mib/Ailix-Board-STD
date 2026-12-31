"""운영콘솔 v2.1.0 접근 검사 (ADM 00.01, 02.04)

기본 거부: 세션, 계정 상태, 운영 역할, 병원 설정을 모두 확인한 때만 연다.
화면에서 숨기는 것과 별개로 모든 API 가 이 검사를 지난다.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import AppException
from app.models.account_control import AccountControl
from app.models.clinical_session import ClinicalSession
from app.models.console import ConsoleSession
from app.models.database import get_db
from app.models.local_account import LocalAccount
from app.services import audit_log, clock
from app.services.console import accounts, roles, vendor
from app.services.console import sessions as console_sessions
from app.services.console import settings as hospital
from app.services.mediup import browser_sessions, features

ENTITY = "ConsoleAccess"
FORBIDDEN = "ADMIN_FORBIDDEN"
# 첫 로그인이거나 임시 비밀번호를 다시 받은 계정. 바꾸기 전에는 운영콘솔 화면과 API 를
# 막고 의료진 02.01a 화면 A 로 보낸다(00.03, TEST-ADM-AUTH-01)
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"


@dataclass(frozen=True)
class ConsoleActor:
    tenant: str
    subject: str
    login: str
    name: str
    dept: str | None
    roles: frozenset[str]
    service_role: str | None
    expires_at: datetime
    session_hash: str
    linked: bool
    applied: hospital.Applied
    # 외부 지원 건별 임시 계정(08.06a)이면 소속과 허용 메뉴. 운영 역할은 없다
    external: str | None = None
    vendor_menus: frozenset[str] = frozenset()

    @property
    def ref(self) -> str:
        if self.external is not None:
            return vendor.principal(self.tenant, self.subject)
        return f"operator:{self.tenant}:{self.subject}"


@dataclass(frozen=True)
class Denial:
    """세션은 있으나 운영콘솔을 열 수 없다(00.01). reason 은 감사 사유 코드"""

    reason: str
    account: LocalAccount | None


def tenant() -> str:
    if not features.on() or not settings.mediup_console_tenant:
        raise AppException("FEATURE_DISABLED", "Not Found", 404)
    return settings.mediup_console_tenant


def expired() -> AppException:
    return AppException(
        "CONSOLE_SESSION_EXPIRED", "세션이 만료되었습니다. 다시 로그인해 주세요.", 401
    )


def change_password() -> AppException:
    return AppException(
        PASSWORD_CHANGE_REQUIRED,
        "비밀번호를 바꾼 뒤 이용할 수 있습니다.",
        403,
        {"next": console_sessions.password_first()},
    )


def forbidden(reason: str) -> AppException:
    # 응답에 운영 정보를 싣지 않는다. 사유 코드만 둔다
    return AppException(
        FORBIDDEN,
        "운영콘솔을 열 수 없는 계정입니다.",
        403,
        {"reason": reason},
    )


def audit_denied(db: AsyncSession, org: str, subject: str | None, reason: str) -> None:
    audit_log.record(
        db,
        audit_log.READ,
        subject or "anonymous",
        entity=ENTITY,
        detail={"event": "ADMIN_ACCESS_DENIED", "reason": reason},
        principal_ref=f"operator:{org}:{subject}" if subject else None,
    )


async def account(db: AsyncSession, org: str, subject: str) -> LocalAccount | None:
    row: LocalAccount | None = await db.scalar(
        select(LocalAccount).where(
            LocalAccount.tenant == org, LocalAccount.subject == subject
        )
    )
    return row


def inactive(row: LocalAccount | None, now: datetime) -> bool:
    return (
        row is None
        or row.state != "active"
        or (row.expires_at is not None and row.expires_at.replace(tzinfo=UTC) <= now)
    )


async def check(
    db: AsyncSession, org: str, row: LocalAccount | None, *, linked: bool
) -> tuple[str | None, hospital.Applied | None]:
    """(거부 사유, 적용 설정). 사유가 None 이면 열 수 있다"""
    now = clock.now()
    pending = row is not None and row.state == "temporary"
    if pending and row is not None:
        # 비밀번호 변경 대기 계정도 회수, 유효기간, 접근 중지, 운영 역할은 먼저 본다
        if row.expires_at is not None and row.expires_at.replace(tzinfo=UTC) <= now:
            return "ACCOUNT_INACTIVE", None
    elif inactive(row, now):
        return "ACCOUNT_INACTIVE", None
    assert row is not None
    control = await db.get(AccountControl, accounts.reference(row))
    if control is not None and control.suspended:
        return "SUSPENDED", None
    if not set(row.ops_roles or []) & set(roles.OPS_ROLES):
        return "NO_OPS_ROLE", None
    if pending:
        return PASSWORD_CHANGE_REQUIRED, None
    try:
        applied = await hospital.applied(db, org)
    except Exception:  # noqa: BLE001 - 설정을 읽지 못하면 허용하지 않는다(기본 거부)
        return "POLICY_UNAVAILABLE", None
    if row.role in roles.SERVICE_ROLES:
        if not applied.dual_role_console or not row.dual_console:
            return "DUAL_ROLE_DISABLED", applied
        if not linked:
            # 겸임 계정은 의료진 화면의 [운영콘솔 열기](00.02)로만 들어온다
            return "DUAL_ROLE_REENTRY", applied
    return None, applied


async def resolve(
    request: Request, db: AsyncSession, org: str
) -> ConsoleActor | Denial | None:
    """None 이면 운영콘솔 세션이 없거나 끝났다"""
    token = request.cookies.get(console_sessions.COOKIE)
    row = await console_sessions.find(db, token, org)
    if row is None:
        if await console_sessions.close_stale(db, token, org):
            await db.commit()
        return None
    if not await console_sessions.parent_alive(db, row):
        await console_sessions.close_orphan(db, row)
        await db.commit()
        return None
    if vendor.is_subject(row.subject):
        return await vendor_actor(db, org, row)
    owner = await account(db, org, row.subject)
    reason, applied = await check(
        db, org, owner, linked=row.parent_token_hash is not None
    )
    if reason or applied is None or owner is None:
        return Denial(reason or "POLICY_UNAVAILABLE", owner)
    return ConsoleActor(
        tenant=org,
        subject=owner.subject,
        login=owner.login,
        name=owner.display,
        dept=owner.department,
        roles=frozenset(r for r in owner.ops_roles if r in roles.OPS_ROLES),
        service_role=owner.role if owner.role in roles.SERVICE_ROLES else None,
        expires_at=row.expires_at.replace(tzinfo=UTC),
        session_hash=row.token_hash,
        linked=row.parent_token_hash is not None,
        applied=applied,
    )


async def vendor_actor(
    db: AsyncSession, org: str, row: ConsoleSession
) -> ConsoleActor | None:
    """외부 지원 임시 계정 세션. 유효 시간 밖이거나 회수한 계정이면 세션을 끝낸다
    (사용 중 세션은 다음 요청에서 종료, TEST-ADM-VENDOR-01)"""
    now = clock.now()
    acc = await vendor.by_subject(db, org, row.subject)
    if acc is None or not vendor.usable(acc, now):
        await vendor.expire_due(db, org, now)
        await console_sessions.end_for(db, org, row.subject)
        await db.commit()
        return None
    try:
        applied = await hospital.applied(db, org)
    except Exception:  # noqa: BLE001 - 설정을 읽지 못하면 열지 않는다
        return None
    return ConsoleActor(
        tenant=org,
        subject=row.subject,
        login=acc.login or vendor.login_of(acc.seq),
        name=acc.login or vendor.login_of(acc.seq),
        dept=acc.affiliation,
        roles=frozenset(),
        service_role=None,
        expires_at=row.expires_at.replace(tzinfo=UTC),
        session_hash=row.token_hash,
        linked=False,
        applied=applied,
        external=acc.affiliation,
        vendor_menus=frozenset(acc.allowed_menus),
    )


def vendor_audit(
    db: AsyncSession,
    actor: ConsoleActor,
    request: Request,
    menu: str | None,
    *,
    allowed: bool,
) -> None:
    route = request.scope.get("route")
    vendor.action(
        db,
        actor.tenant,
        actor.subject,
        actor.login,
        actor.external or "",
        method=request.method,
        path=str(getattr(route, "path", "") or request.url.path),
        menu=menu,
        allowed=allowed,
    )


async def any_actor(
    request: Request, db: AsyncSession = Depends(get_db)
) -> ConsoleActor:
    """운영 계정과 외부 지원 계정 모두. 외부 지원을 받는 곳은 require_roles(vendor=)"""
    org = tenant()
    browser_sessions.browser_request(request)
    found = await resolve(request, db, org)
    if found is None:
        raise expired()
    if isinstance(found, Denial):
        audit_denied(
            db, org, found.account.subject if found.account else None, found.reason
        )
        await db.commit()
        if found.reason == PASSWORD_CHANGE_REQUIRED:
            raise change_password()
        raise forbidden(found.reason)
    db.info["account_manager_ref"] = found.ref
    return found


AnyActor = Annotated[ConsoleActor, Depends(any_actor)]


async def console_actor(
    request: Request, actor: AnyActor, db: AsyncSession = Depends(get_db)
) -> ConsoleActor:
    """운영 계정만. 외부 지원 계정은 허용 메뉴를 밝힌 조회 API 에서만 받는다"""
    if actor.external is not None:
        vendor_audit(db, actor, request, None, allowed=False)
        await db.commit()
        raise forbidden("VENDOR_SCOPE")
    return actor


Actor = Annotated[ConsoleActor, Depends(console_actor)]


def require_roles(
    *allowed: str, vendor_menu: str | None = None
) -> Callable[..., Awaitable[ConsoleActor]]:
    """운영 역할 검사. vendor_menu 를 주면 그 메뉴를 허용받은 외부 지원 계정도
    조회(GET)만 한다. 외부 지원의 요청은 허용 · 거부 모두 감사에 남는다"""
    wanted = frozenset(allowed)
    assert wanted <= set(roles.OPS_ROLES)
    assert vendor_menu is None or vendor_menu in vendor.MENUS

    async def authorize(
        request: Request, actor: AnyActor, db: AsyncSession = Depends(get_db)
    ) -> ConsoleActor:
        if actor.external is not None:
            ok = (
                vendor_menu is not None
                and vendor_menu in actor.vendor_menus
                and request.method in ("GET", "HEAD")
            )
            vendor_audit(db, actor, request, vendor_menu, allowed=ok)
            await db.commit()
            if not ok:
                raise forbidden("VENDOR_SCOPE")
            return actor
        if not actor.roles & wanted:
            audit_denied(db, actor.tenant, actor.subject, "ROLE_REQUIRED")
            await db.commit()
            raise forbidden("ROLE_REQUIRED")
        return actor

    return authorize


AccountManagerActor = Annotated[ConsoleActor, Depends(require_roles("account_manager"))]


async def clinical_account(
    db: AsyncSession, request: Request, org: str
) -> tuple[ClinicalSession, LocalAccount] | None:
    """같은 브라우저의 의료진 세션과 그 계정. 겸임 진입(00.02)과 00.01 안내에 쓴다"""
    token = request.cookies.get(browser_sessions.COOKIE)
    if not token:
        return None
    row = await db.get(ClinicalSession, browser_sessions.digest(token))
    if (
        row is None
        or row.expires_at.replace(tzinfo=UTC) <= clock.now()
        or not row.credential_hash.startswith("local:")
    ):
        return None
    owner: LocalAccount | None = await db.scalar(
        select(LocalAccount).where(
            LocalAccount.tenant == org,
            LocalAccount.credential_tag == row.credential_hash,
        )
    )
    return (row, owner) if owner else None
