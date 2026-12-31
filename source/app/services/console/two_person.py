"""되돌리기 어려운 실행의 확인: 비밀번호 다시 확인과 2인 승인

대상은 정책 적용(03.05a), 삭제 실행(03.08a), 복구 실행(07.02)이다(02.04 명세). 2인
승인을 쓰는지는 적용된 병원 설정(03.10 ⑮)을 따른다. 켜기 · 끄기 · 유예는
`approval_mode` 에 있다.
"""

from collections.abc import Collection

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies.console import ConsoleActor
from app.exceptions import AppException
from app.services import audit_log, clock
from app.services.console import accounts, approval_mode
from app.services.console import settings as hospital
from app.services.mediup import local_credentials as local

ENTITY = "ConsoleSession"


async def required(db: AsyncSession, tenant: str) -> bool:
    return (await hospital.applied(db, tenant)).two_person


def record(db: AsyncSession, actor: ConsoleActor, event: str, **detail: object) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        actor.subject,
        entity=ENTITY,
        detail={"event": event, **detail},
        principal_ref=actor.ref,
    )


async def check_password(
    db: AsyncSession, actor: ConsoleActor, secret: str, action: str
) -> None:
    """실행하는 사람의 비밀번호를 다시 확인한다. 틀린 횟수는 로그인 실패에 합친다

    401 은 화면이 세션 만료로 다루므로 422 로 돌려준다. 값은 어디에도 남기지 않는다.
    """
    now = clock.now()
    row = await local.locked(db, actor.tenant, actor.login)
    if row is None or row.subject != actor.subject:
        raise mismatch()
    if accounts.current(row.hold_until, now):
        record(db, actor, "REAUTH_FAILED", reason="LOCKED", action=action)
        await db.commit()
        raise AppException(
            "ACCOUNT_LOCKED",
            "비밀번호를 여러 번 틀려 잠시 실행할 수 없습니다. "
            "잠시 뒤 다시 시도해 주세요.",
            423,
        )
    if await local.matches(secret, row.password_hash):
        row.failures = 0
        return
    if settings.mediup_reauth_counts_toward_lock:
        row.failures += 1
    if row.failures >= settings.mediup_login_lock_failures:
        row.hold_until = local.lock_until(now)
        row.failures = 0
        record(db, actor, "ACCOUNT_LOCKED", cause="REAUTH")
    record(db, actor, "REAUTH_FAILED", action=action)
    await db.commit()
    raise mismatch()


def mismatch() -> AppException:
    return AppException(
        "PASSWORD_MISMATCH", "비밀번호가 맞지 않습니다.", 422, {"field": "password"}
    )


async def approver_exists(
    db: AsyncSession, actor: ConsoleActor, extra: str | None = None
) -> bool:
    """본인 말고 지금 승인할 정책관리자가 있는지. extra 는 함께 필요한 추가 권한"""
    for row in await approval_mode.managers(db, actor.tenant):
        granted: Collection[str] = row.extra_permissions or []
        if row.subject != actor.subject and (extra is None or extra in granted):
            return True
    return False


def no_approver() -> AppException:
    return AppException(
        "NO_APPROVER",
        "승인할 다른 정책관리자가 없습니다. "
        "계정과 권한에서 정책관리자를 추가해 주세요.",
        409,
    )


def same_approver() -> AppException:
    return AppException("SAME_APPROVER", "다른 정책관리자가 승인해야 합니다.", 409)
