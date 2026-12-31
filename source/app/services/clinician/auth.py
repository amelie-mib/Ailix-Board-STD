"""의료진 계정과 인증(01.01, 02.01 ~ 02.04, 02.01a)

계정은 운영콘솔이 발급한 LocalAccount 를 그대로 쓴다(ADM 02.05). 세션은 의료진 세션
(browser_sessions)과 운영콘솔 세션(console sessions) 두 가지이고 이 모듈은 둘을 새로
만들지 않고 기존 함수로 발급한다. 비밀번호 규칙과 잠금 값은 local_credentials 와 설치 값
(MEDIUP_LOGIN_LOCK_FAILURES · MEDIUP_LOGIN_LOCK_MINUTES)을 그대로 쓴다.

감사는 audit_log.record 하나로 남긴다. 이벤트 이름은 Figma 의료진 블록과 ADM 06.01 의
이름 그대로다. 비밀번호와 환자 본문은 어디에도 남기지 않는다.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import AppException
from app.models.account_control import AccountControl
from app.models.clinical_session import ClinicalSession
from app.models.console import ConsoleSession
from app.models.local_account import LocalAccount
from app.services import audit_log
from app.services.console import accounts, roles
from app.services.console import sessions as console_sessions
from app.services.console import settings as console_settings
from app.services.mediup import browser_sessions
from app.services.mediup import local_credentials as local

ENTITY = "LocalClinicalAccount"
SERVICE_ROLES = ("clinician", "support", "intake")

# 화면 주소. 02.01a 는 운영콘솔이 보내는 주소(console sessions)를 그대로 쓴다.
# 03.01 · 03.02b 는 묶음 3 화면이라 경로만 둔다
LOGIN = "/mediup/login"
EXPIRED = "/mediup/session-expired"
PASSWORD_FIRST = console_sessions.PASSWORD_FIRST
PASSWORD_CHANGE = console_sessions.PASSWORD_CHANGE
CASES = "/mediup/cases"
INTAKE_STATUS = "/mediup/intake"
CONSOLE_ENTER = "/console/enter"

# 02.02 실패 사유(LOGIN_FAILED reason)
INVALID = "INVALID"
FORBIDDEN = "FORBIDDEN"
LOCKED = "LOCKED"
AUTH_UNAVAILABLE = "AUTH_UNAVAILABLE"
INITIAL_EXPIRED = "INITIAL_EXPIRED"

# 02.01a 실패 코드(API-CLN-PW)
INVALID_CURRENT = "INVALID_CURRENT"
POLICY_VIOLATION = "POLICY_VIOLATION"
REUSED = "REUSED"
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"

# 01.01 · 01.03-L · 02.03a · 02.01a 에서 누른 로그아웃(LOGOUT 경로)
LOGOUT_PATHS = ("HEADER", "UNSAVED", "WARNING", "PASSWORD")


def invalid() -> AppException:
    # 계정 존재 여부를 드러내지 않는 문구 하나(02.02 ②, DEV-17)
    return AppException(
        "LOGIN_INVALID",
        "아이디 또는 비밀번호가 맞지 않습니다. 계속 로그인할 수 없으면 병원 계정 "
        "관리자에게 문의해 주세요.",
        401,
    )


def forbidden() -> AppException:
    return AppException(
        "LOGIN_FORBIDDEN", "이 계정으로 현재 서비스를 이용할 수 없습니다.", 403
    )


def locked() -> AppException:
    return AppException(
        "ACCOUNT_LOCKED",
        "지금은 이 계정으로 로그인할 수 없습니다. 잠시 뒤 다시 시도하거나 병원 계정 "
        "관리자에게 잠금 해제를 요청해 주세요.",
        423,
    )


def initial_expired() -> AppException:
    return AppException(
        "TEMP_PASSWORD_EXPIRED",
        "사용 기한이 지났습니다. 병원 계정 관리자에게 다시 발급을 요청해 주세요.",
        401,
    )


def unavailable() -> AppException:
    return AppException("AUTH_UNAVAILABLE", "로그인 서비스에 연결할 수 없습니다.", 503)


def change_required() -> AppException:
    return AppException(
        PASSWORD_CHANGE_REQUIRED,
        "비밀번호를 바꾼 뒤 이용할 수 있습니다.",
        403,
        {"next": PASSWORD_FIRST},
    )


def form_error() -> AppException:
    # 입력값을 응답에 다시 싣지 않는다(비밀번호가 섞일 수 있음)
    return AppException("AUTH_FORM", "입력 형식을 확인해 주세요.", 422)


def password_error(code: str) -> AppException:
    return AppException(code, code, 422)


def tenant() -> str:
    org = settings.mediup_console_tenant
    if not org or local.policy(org) is None:
        raise unavailable()
    return org


def unavailable_audit(db: AsyncSession, cause: str) -> None:
    """02.02 서버 실패 LOGIN_FAILED(AUTH_UNAVAILABLE). 익명, 입력값은 남기지 않음"""
    audit_log.record(
        db,
        audit_log.UPDATE,
        "-",
        actor=None,
        entity=ENTITY,
        detail={"event": "LOGIN_FAILED", "reason": AUTH_UNAVAILABLE, "cause": cause},
    )


def reference(row: LocalAccount) -> str:
    return f"person:{row.tenant}:{row.subject}"


def user_key(row: LocalAccount) -> str:
    """02.03 다시 로그인 때 같은 사용자인지 화면이 비교하는 값. 계정은 드러내지 않음"""
    return hashlib.sha256(reference(row).encode()).hexdigest()[:16]


def record(db: AsyncSession, row: LocalAccount, event: str, **detail: object) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        row.subject,
        actor=reference(row),
        entity=ENTITY,
        detail={"event": event, "tenant": row.tenant, "role": row.role, **detail},
        principal_ref=reference(row),
    )


def has_service(row: LocalAccount) -> bool:
    return row.role in SERVICE_ROLES


def ops_roles(row: LocalAccount) -> frozenset[str]:
    return frozenset(r for r in (row.ops_roles or []) if r in roles.OPS_ROLES)


def now() -> datetime:
    return datetime.now(UTC)


def pending(row: LocalAccount) -> bool:
    """첫 로그인 전이거나 임시 비밀번호를 다시 받은 계정(02.01a 화면 A)"""
    return row.state == "temporary"


def first_screen(row: LocalAccount) -> str:
    """02.01 ⑤ · 02.01a ⑤ 성공 뒤 역할별 첫 화면"""
    if row.role in ("clinician", "support"):
        return CASES
    if row.role == "intake":
        return INTAKE_STATUS
    return roles.first_screen(ops_roles(row))


def console_home(row: LocalAccount) -> str:
    """운영콘솔에서 온 경우의 첫 화면(운영 역할별)"""
    return roles.first_screen(ops_roles(row))


async def account(db: AsyncSession, org: str, login: str) -> LocalAccount | None:
    return await local.locked(db, org, login)


async def suspended(db: AsyncSession, row: LocalAccount) -> bool:
    control = await db.get(AccountControl, reference(row))
    return bool(control and control.suspended)


async def usable(db: AsyncSession, row: LocalAccount) -> bool:
    """권한 없음(02.02): 회수, 유효기간 지남, 접근 중지, 서비스 · 운영 역할 모두 없음"""
    if row.state == "revoked" or not local.current(row.expires_at):
        return False
    if await suspended(db, row):
        return False
    return has_service(row) or bool(ops_roles(row))


def count_failure(db: AsyncSession, row: LocalAccount, cause: str) -> bool:
    """실패 횟수를 늘리고 잠기면 참. 남은 횟수는 어디에도 돌려주지 않는다(DEV-17)"""
    row.failures += 1
    if row.failures >= settings.mediup_login_lock_failures:
        row.hold_until = local.lock_until(now())
        row.failures = 0
        record(db, row, "ACCOUNT_LOCKED", cause=cause)
        return True
    return False


@dataclass(frozen=True)
class Issued:
    next: str
    password_change_required: bool
    clinical: tuple[str, datetime] | None = None
    console: str | None = None
    instance: str | None = None
    key: str = ""


async def issue(
    db: AsyncSession, request: Request, row: LocalAccount
) -> tuple[tuple[str, datetime] | None, str | None]:
    """서비스 역할이 있으면 의료진 세션, 운영 전용이면 운영콘솔 세션을 발급한다"""
    if has_service(row):
        person = local.person(row, allow_expired=False)
        if person is None:
            raise forbidden()
        version = 0
        control = await db.get(AccountControl, reference(row))
        if control is not None:
            version = control.version
        minutes = await browser_sessions.clinician_idle(db)
        token, expiry = await browser_sessions.issue_row(
            db,
            "",
            person.reference,
            request.cookies.get(browser_sessions.COOKIE),
            minutes,
            account_version=version,
            local_tag=row.credential_tag,
        )
        return (token, expiry), None
    applied = await console_settings.applied(db, row.tenant)
    token, _ = await console_sessions.issue(
        db,
        row.tenant,
        row.subject,
        row.version,
        applied.console_idle_min,
        previous=request.cookies.get(console_sessions.COOKIE),
    )
    return None, token


async def login(
    db: AsyncSession,
    request: Request,
    login_id: str,
    secret: str,
    *,
    from_console: bool = False,
) -> Issued:
    """API-CLN-01 인증. 실패는 02.02 의 다섯 갈래(불일치, 권한, 잠김, 기한, 서버)"""
    try:
        org = tenant()
        row = await account(db, org, login_id)
    except AppException as error:
        if error.code == AUTH_UNAVAILABLE:
            unavailable_audit(db, "SETTINGS")
            await db.commit()
        raise
    except SQLAlchemyError:
        # 계정 저장소에 닿지 못함. 기록도 실패할 수 있어 새 연결로 한 번만 시도한다
        await db.rollback()
        unavailable_audit(db, "STORE")
        try:
            await db.commit()
        except SQLAlchemyError:
            await db.rollback()
        raise unavailable() from None
    valid = await local.matches(secret, row.password_hash if row else None)
    if row is None:
        raise invalid()
    if accounts.current(row.hold_until, now()):
        record(db, row, "LOGIN_FAILED", reason=LOCKED)
        await db.commit()
        raise locked()
    if not valid:
        was_locked = count_failure(db, row, "LOGIN")
        record(db, row, "LOGIN_FAILED", reason=INVALID)
        await db.commit()
        raise locked() if was_locked else invalid()
    # 비밀번호가 맞은 뒤에만 권한 없음과 기한을 알린다(02.02 기획 판단)
    if not await usable(db, row):
        record(db, row, "LOGIN_FAILED", reason=FORBIDDEN)
        await db.commit()
        raise forbidden()
    if pending(row) and not local.current(row.initial_until):
        record(db, row, "LOGIN_FAILED", reason=INITIAL_EXPIRED)
        await db.commit()
        raise initial_expired()
    row.failures = 0
    row.hold_until = None
    clinical, console = await issue(db, request, row)
    record(db, row, "LOGIN_SUCCESS")
    await db.commit()
    change = pending(row)
    return Issued(
        next=(PASSWORD_FIRST + ("" if clinical else console_sessions.FROM_CONSOLE))
        if change
        else (CONSOLE_ENTER if from_console and clinical and ops_roles(row) else "")
        or first_screen(row),
        password_change_required=change,
        clinical=clinical,
        console=console,
        instance=browser_sessions.digest(clinical[0])[:32] if clinical else None,
        key=user_key(row),
    )


# ---------------------------------------------------------------- 세션 찾기


@dataclass(frozen=True)
class Found:
    row: LocalAccount
    kind: str  # clinical | console
    token_hash: str
    expires_at: datetime


async def clinical_session(
    db: AsyncSession, request: Request
) -> tuple[ClinicalSession | None, bool]:
    """(세션 행, 만료로 끝났는가). 쿠키가 없으면 (None, False)"""
    token = request.cookies.get(browser_sessions.COOKIE)
    if not token:
        return None, False
    row = await db.get(ClinicalSession, browser_sessions.digest(token))
    if row is None:
        return None, False
    if row.expires_at.replace(tzinfo=UTC) <= now():
        return row, True
    return row, False


async def owner(db: AsyncSession, credential_tag: str) -> LocalAccount | None:
    found: LocalAccount | None = await db.scalar(
        select(LocalAccount).where(LocalAccount.credential_tag == credential_tag)
    )
    return found


async def current(
    db: AsyncSession, request: Request, *, from_console: bool = False
) -> Found | None:
    """지금 브라우저의 계정. 비밀번호 변경 대기 계정도 찾는다(02.01a)

    운영콘솔에서 온 경우(?from=console)만 운영콘솔 세션을 본다.
    """
    session, ended = await clinical_session(db, request)
    if (
        session is not None
        and not ended
        and session.credential_hash.startswith("local:")
    ):
        row = await owner(db, session.credential_hash)
        if row is not None and reference(row) == session.subject:
            return Found(row, "clinical", session.token_hash, session.expires_at)
    if from_console:
        token = request.cookies.get(console_sessions.COOKIE)
        if token:
            console = await db.get(ConsoleSession, console_sessions.digest(token))
            if console is not None and console.expires_at.replace(tzinfo=UTC) > now():
                row = await db.scalar(
                    select(LocalAccount).where(
                        LocalAccount.tenant == console.tenant,
                        LocalAccount.subject == console.subject,
                    )
                )
                if row is not None:
                    return Found(row, "console", console.token_hash, console.expires_at)
    return None


async def expire(db: AsyncSession, request: Request) -> bool:
    """02.03: 서버 기준으로 끝난 의료진 세션이면 SESSION_EXPIRED 를 남기고 지운다"""
    session, ended = await clinical_session(db, request)
    if session is None or not ended:
        return False
    row = (
        await owner(db, session.credential_hash)
        if session.credential_hash.startswith("local:")
        else None
    )
    await db.execute(
        delete(ClinicalSession).where(ClinicalSession.token_hash == session.token_hash)
    )
    if row is not None:
        record(db, row, "SESSION_EXPIRED")
    await db.commit()
    return True


async def logout(db: AsyncSession, request: Request, path: str) -> None:
    """API-CLN-01 로그아웃. 서버 세션을 끝내고 LOGOUT(경로)를 남긴다"""
    session, _ = await clinical_session(db, request)
    if session is None:
        return
    row = (
        await owner(db, session.credential_hash)
        if session.credential_hash.startswith("local:")
        else None
    )
    await db.execute(
        delete(ClinicalSession).where(ClinicalSession.token_hash == session.token_hash)
    )
    if row is not None:
        record(db, row, "LOGOUT", path=path)
    await db.commit()


# ---------------------------------------------------------------- 01.01 내 정보


def role_text(row: LocalAccount, applied: console_settings.Applied) -> dict[str, str]:
    """01.01 ③ 역할 줄. 화면이 문구로 바꾼다(i18n 키와 값)"""
    if row.role == "clinician":
        value, _ = accounts.approve_state(row, applied)
        return {
            "role": "clinician",
            "position": row.position or "",
            "approve": "yes" if value else "no",
        }
    return {"role": row.role}


async def me(db: AsyncSession, found: Found) -> dict[str, object]:
    row = found.row
    applied = await console_settings.applied(db, row.tenant)
    return {
        "name": row.display,
        "org": settings.mediup_hospital_name,
        "dept": row.department,
        "role": role_text(row, applied),
        "idleMinutes": applied.clinician_idle_min,
        "sessionExpiresAt": found.expires_at.replace(tzinfo=UTC).isoformat(),
        "serverNow": now().isoformat(),
        "warningSeconds": browser_sessions.WARNING_SECONDS,
        "sessionInstance": found.token_hash[:32],
        "userKey": user_key(row),
        # 02.04 ⑤: 운영 역할, 병원 설정 03.10 ⑤, 계정의 겸임 허용이 모두 있을 때만
        "canSwitch": bool(
            has_service(row)
            and ops_roles(row)
            and applied.dual_role_console
            and row.dual_console
        ),
        "passwordChangeRequired": pending(row),
    }


# ---------------------------------------------------------------- 02.01a


async def end_all(db: AsyncSession, row: LocalAccount) -> None:
    """같은 계정의 의료진 · 운영콘솔 세션을 모두 끊는다(바꾼 뒤 이전 세션 종료)"""
    await db.execute(
        delete(ClinicalSession).where(ClinicalSession.subject == reference(row))
    )
    await db.execute(
        delete(ConsoleSession).where(
            ConsoleSession.tenant == row.tenant, ConsoleSession.subject == row.subject
        )
    )


async def change_password(
    db: AsyncSession,
    request: Request,
    found: Found,
    secret: str,
    new_secret: str,
) -> Issued:
    """API-CLN-PW. 규칙은 서버가 다시 검사한다(화면 검사만 믿지 않음)"""
    row = await account(db, found.row.tenant, found.row.login)
    if row is None:
        raise invalid()
    mode = "FIRST" if pending(row) else "SELF"
    if accounts.current(row.hold_until, now()):
        raise locked()
    if pending(row) and not local.current(row.initial_until):
        record(db, row, "PASSWORD_CHANGE_FAILED", reason=INITIAL_EXPIRED, mode=mode)
        await end_all(db, row)
        await db.commit()
        raise initial_expired()
    if not await local.matches(secret, row.password_hash):
        # 지금 비밀번호 불일치는 로그인 실패 횟수에 합친다(02.02 잠김과 같은 규칙)
        was_locked = count_failure(db, row, "PASSWORD_CHANGE")
        record(db, row, "PASSWORD_CHANGE_FAILED", reason=INVALID_CURRENT, mode=mode)
        if was_locked:
            await end_all(db, row)
        await db.commit()
        raise locked() if was_locked else password_error(INVALID_CURRENT)
    if new_secret == secret:
        # 직전 비밀번호 = 지금 비밀번호(임시 포함). 평문 이력은 두지 않는다
        record(db, row, "PASSWORD_CHANGE_FAILED", reason=REUSED, mode=mode)
        await db.commit()
        raise password_error(REUSED)
    problem = local.password_problem(new_secret, row.login)
    if problem:
        record(
            db,
            row,
            "PASSWORD_CHANGE_FAILED",
            reason=POLICY_VIOLATION,
            rule=problem,
            mode=mode,
        )
        await db.commit()
        raise password_error(POLICY_VIOLATION)
    row.password_hash = await local.hash_secret(new_secret)
    row.state = "active"
    row.version += 1
    row.failures = 0
    row.initial_until = row.recovery_until = None
    row.recovery_by = None
    record(db, row, "PASSWORD_CHANGED", mode=mode)
    await end_all(db, row)
    await db.flush()
    if found.kind == "console":
        applied = await console_settings.applied(db, row.tenant)
        token, _ = await console_sessions.issue(
            db, row.tenant, row.subject, row.version, applied.console_idle_min
        )
        await db.commit()
        return Issued(
            next=first_screen(row) if mode == "FIRST" else "",
            password_change_required=False,
            console=token,
            key=user_key(row),
        )
    clinical, console = await issue(db, request, row)
    await db.commit()
    return Issued(
        next=first_screen(row) if mode == "FIRST" else "",
        password_change_required=False,
        clinical=clinical,
        console=console,
        instance=browser_sessions.digest(clinical[0])[:32] if clinical else None,
        key=user_key(row),
    )
