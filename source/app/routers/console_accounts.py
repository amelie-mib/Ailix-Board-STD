"""운영콘솔 계정과 권한 API (ADM 02.01, 02.02, 02.05). 실제 경로는 docs/api-map.md

운영콘솔은 환자 이름, 등록번호, 파일명, 문서 내용을 다루지 않는다. 검색도 계정의 이름과
아이디만 쓴다.
"""

import re
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies.console import AccountManagerActor, ConsoleActor
from app.dependencies.locale import request_locale
from app.exceptions import AppException
from app.models.account_control import AccountControl
from app.models.console import AccountSupervisor
from app.models.database import get_db
from app.models.local_account import LocalAccount
from app.services import audit_log, clock
from app.services.console import accounts, folders, intake, roles
from app.services.console import sessions as console_sessions
from app.services.mediup import local_credentials as local

router = APIRouter(prefix="/api/v1/console", include_in_schema=False)
DB = Annotated[AsyncSession, Depends(get_db)]
Locale = Annotated[str, Depends(request_locale)]
NO_STORE = {"Cache-Control": "no-store"}
ENTITY = "ConsoleAccount"
Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^[^\x00-\x1f\x7f]+$"),
]
LOGIN_PATTERN = re.compile(r"[A-Za-z0-9._-]{3,64}")
Ref = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


def reply(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def invalid(code: str, message: str, field: str | None = None) -> AppException:
    return AppException(code, message, 422, {"field": field} if field else None)


def record(
    db: AsyncSession,
    actor: ConsoleActor,
    subject: str,
    event: str,
    action: str = audit_log.UPDATE,
    **detail: object,
) -> None:
    audit_log.record(
        db,
        action,
        subject,
        actor=actor.login,
        entity=ENTITY,
        detail={"event": event, **detail},
        principal_ref=actor.ref,
    )


async def tenant_rows(db: AsyncSession, org: str) -> list[LocalAccount]:
    return list(
        await db.scalars(
            select(LocalAccount)
            .where(LocalAccount.tenant == org)
            .order_by(LocalAccount.display, LocalAccount.login)
        )
    )


def departments(rows: list[LocalAccount], extra: list[str] | None = None) -> list[str]:
    """소속 선택지: 설치 설정, 운영콘솔에서 더한 진료과(03.09a ⑨), 계정에 쓰인 값"""
    found = {r.department for r in rows if r.department}
    return sorted(set(settings.mediup_console_departments) | found | set(extra or []))


def initial_hours(org: str) -> int:
    """임시 비밀번호 사용 기한(02.05 ⑨, 요청 R-11 72시간 [제안])"""
    rules = local.policy(org)
    if rules is None or rules is local.CONSOLE_POLICY:
        return settings.mediup_temp_password_hours
    return rules.initial_hours


# ---------------------------------------------------------------- 02.01


@router.get("/users")
async def list_users(
    actor: AccountManagerActor,
    db: DB,
    locale: Locale,
    q: Annotated[str | None, Query(max_length=80)] = None,
    role: Literal["all", "clinician", "support", "intake", "ops"] = "all",
    dept: Annotated[str | None, Query(max_length=80)] = None,
    filter: Literal["all", "suspended", "ending", "folder_failed"] = "all",
) -> JSONResponse:
    """API-ADM-USER-01. 이름순. 검색어 원문은 감사에 남기지 않는다"""
    now = clock.now()
    rows = await tenant_rows(db, actor.tenant)
    controls = await accounts.controls(db, actor.tenant)
    supervision = await accounts.supervision(db, actor.tenant, accounts.today())
    term = (q or "").strip().casefold()

    def matches(row: LocalAccount) -> bool:
        if term and term not in row.display.casefold() and term not in row.login:
            return False
        if role == "ops" and not set(row.ops_roles or []) & set(roles.OPS_ROLES):
            return False
        if role not in ("all", "ops") and row.role != role:
            return False
        return not dept or row.department == dept

    items = [
        accounts.summary(
            row,
            control=controls.get(accounts.reference(row)),
            supervision=supervision.get(row.subject),
            applied=actor.applied,
            locale=locale,
            now=now,
        )
        for row in rows
        if matches(row)
    ]
    # 자동 인입 병원이면 '폴더 만들지 못함'(03.09a)을 함께 보인다
    config = await intake.applied(db, actor.tenant)
    live = {s.ref for s in config.active_sources()}
    failed = {
        f.subject
        for f in await folders.folder_rows(db, actor.tenant)
        if f.status == folders.FAILED and f.source_ref in live
    }
    for i in items:
        i["folderFailed"] = config.auto and i["userRef"] in failed
    counts = {
        "all": len(items),
        "suspended": sum(1 for i in items if i["status"] == accounts.SUSPENDED),
        "ending": sum(1 for i in items if i["supervisors"]["ending"]),
    }
    if config.auto:
        counts["folder_failed"] = sum(1 for i in items if i["folderFailed"])
    if filter == "suspended":
        items = [i for i in items if i["status"] == accounts.SUSPENDED]
    elif filter == "ending":
        items = [i for i in items if i["supervisors"]["ending"]]
    elif filter == "folder_failed":
        items = [i for i in items if i["folderFailed"]]
    record(
        db,
        actor,
        actor.tenant,
        "USER_LIST_VIEWED",
        audit_log.READ,
        searched=bool(term),
        role=role,
        dept=bool(dept),
        filter=filter,
    )
    await db.commit()
    return reply(
        {
            "users": items,
            "counts": counts,
            "autoIntake": config.auto,
            "departments": departments(
                rows, await folders.dept_names(db, actor.tenant)
            ),
        }
    )


# ---------------------------------------------------------------- 02.02


async def owned(db: AsyncSession, org: str, user_ref: str) -> LocalAccount:
    row: LocalAccount | None = await db.scalar(
        select(LocalAccount)
        .where(LocalAccount.tenant == org, LocalAccount.subject == user_ref)
        .with_for_update()
    )
    if row is None:
        raise AppException("USER_NOT_FOUND", "계정을 찾을 수 없습니다.", 404)
    return row


async def open_supervisors(
    db: AsyncSession, org: str, subject: str
) -> list[AccountSupervisor]:
    """해제하지 않은 지정. 종료일이 지난 줄('끝남')도 포함한다"""
    return list(
        await db.scalars(
            select(AccountSupervisor)
            .where(
                AccountSupervisor.tenant == org,
                AccountSupervisor.subject == subject,
                AccountSupervisor.ended_at.is_(None),
            )
            .order_by(AccountSupervisor.ends_on)
        )
    )


def supervisor_state(ends_on: date, on: date) -> str:
    if ends_on < on:
        return "ended"
    if ends_on - on <= timedelta(accounts.ENDING_DAYS):
        return "ending"
    return "active"


def needs_supervisor(role: str, position: str | None) -> bool:
    return role == "support" or (role == "clinician" and position == "RESIDENT")


def scope_key(row: LocalAccount) -> str:
    """02.02 ④ 접근 범위 타일"""
    if row.role == "intake":
        return "own_intake"
    if needs_supervisor(row.role, row.position):
        return "supervisors"
    if row.role == "clinician":
        return "own"
    return "none"


async def detail(
    db: AsyncSession, actor: ConsoleActor, row: LocalAccount, locale: str
) -> dict[str, Any]:
    now = clock.now()
    on = accounts.today()
    hide_before = on - timedelta(settings.mediup_supervision_ended_days)
    control = await db.get(AccountControl, accounts.reference(row))
    links = [
        s
        for s in await open_supervisors(db, actor.tenant, row.subject)
        if s.ends_on >= hide_before
    ]
    people: dict[str, LocalAccount] = {}
    if links:
        found = await db.scalars(
            select(LocalAccount).where(
                LocalAccount.tenant == actor.tenant,
                LocalAccount.subject.in_([s.supervisor for s in links]),
            )
        )
        people = {r.subject: r for r in found}
    controls = await accounts.controls(db, actor.tenant)
    live = [s.ends_on for s in links if s.ends_on >= on]
    supervision = accounts.Supervision(len(live), min(live, default=None))
    value, _ = accounts.approve_state(row, actor.applied)
    summary = accounts.summary(
        row,
        control=control,
        supervision=supervision,
        applied=actor.applied,
        locale=locale,
        now=now,
    )

    def suspended(subject: str) -> bool:
        c = controls.get(f"person:{actor.tenant}:{subject}")
        return bool(c and c.suspended)

    return {
        **summary,
        "serviceText": accounts.service_text(row, locale),
        "approveDefault": actor.applied.approve_defaults.get(row.position or "")
        if row.role == "clinician"
        else None,
        "approveException": row.approve_exception,
        "scopes": {
            "dualConsole": row.dual_console,
            "deptIntakeView": row.dept_intake_view,
        },
        "scope": scope_key(row),
        "supervisorList": [
            {
                "supervisorRef": s.supervisor,
                "name": people[s.supervisor].display
                if s.supervisor in people
                else None,
                "dept": people[s.supervisor].department
                if s.supervisor in people
                else None,
                "endsOn": s.ends_on.isoformat(),
                "state": supervisor_state(s.ends_on, on),
                "suspended": suspended(s.supervisor),
            }
            for s in links
        ],
        "settings": {
            "dualRoleConsole": actor.applied.dual_role_console,
            "deptIntakeView": actor.applied.dept_intake_view,
            "supervisionMaxDays": settings.mediup_supervision_max_days,
        },
        "approveEffective": value,
        "self": row.subject == actor.subject,
        "lockedLocal": accounts.current(row.hold_until, now),
        # 02.02 ⑤-7 계정 보안: 버튼마다 쓸 수 있는지와 못 쓰는 이유
        "security": security(row, actor, control, now),
    }


def security(
    row: LocalAccount,
    actor: ConsoleActor,
    control: AccountControl | None,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """[잠금 해제]는 '잠김'일 때만, [임시 비밀번호 다시 발급]은 '접근 중지'가 아니면.

    본인 계정에는 둘 다 쓸 수 없다. 운영 역할 계정은 병원 복구 절차(02.05, Q-09)를
    따른다.
    """
    state = accounts.status(row, control, now)
    common = (
        "SELF"
        if row.subject == actor.subject
        else "OPS_ACCOUNT"
        if row.ops_roles
        else None
    )
    unlock = common or (None if state == accounts.LOCKED else "NOT_LOCKED")
    reissue = common or ("SUSPENDED" if state == accounts.SUSPENDED else None)
    return {
        "unlock": {"enabled": unlock is None, "reason": unlock},
        "reissue": {"enabled": reissue is None, "reason": reissue},
    }


@router.get("/users/{user_ref}")
async def get_user(
    user_ref: str, actor: AccountManagerActor, db: DB, locale: Locale
) -> JSONResponse:
    row = await owned(db, actor.tenant, user_ref)
    body = await detail(db, actor, row, locale)
    await db.commit()
    return reply(body)


class ApproveException(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: bool
    reason: Annotated[Line, StringConstraints(min_length=1, max_length=200)]


class SupervisorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supervisorRef: Ref
    endsOn: date


class Scopes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dualConsole: bool = False
    deptIntakeView: bool = False


class PermissionChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["clinician", "support", "intake"] | None = None
    position: Literal["SPECIALIST", "RESIDENT"] | None = None
    approveException: ApproveException | None = None
    # 운영 역할은 02.04 에서 사유와 함께 바꾼다(open-questions Q-08). 보내면 지금 값과
    # 같아야 한다
    opsRoles: list[str] | None = Field(default=None, max_length=5)
    scopes: Scopes = Field(default_factory=Scopes)
    supervisors: list[SupervisorIn] = Field(default_factory=list, max_length=20)
    expectedVersion: int = Field(ge=1)
    requestId: UUID


async def eligible_supervisor(db: AsyncSession, org: str, subject: str) -> bool:
    row: LocalAccount | None = await db.scalar(
        select(LocalAccount).where(
            LocalAccount.tenant == org,
            LocalAccount.subject == subject,
            LocalAccount.role == "clinician",
            LocalAccount.position == "SPECIALIST",
            LocalAccount.state == "active",
        )
    )
    if row is None or not local.current(row.expires_at):
        return False
    control = await db.get(AccountControl, accounts.reference(row))
    return not (control is not None and control.suspended)


async def other_managers(db: AsyncSession, org: str, subject: str) -> int:
    """이 계정 말고 쓸 수 있는 계정관리자 수"""
    controls = await accounts.controls(db, org)
    count = 0
    for row in await tenant_rows(db, org):
        control = controls.get(accounts.reference(row))
        if (
            row.subject != subject
            and "account_manager" in (row.ops_roles or [])
            and row.state != "revoked"
            and local.current(row.expires_at)
            and not (control is not None and control.suspended)
        ):
            count += 1
    return count


def ops_choice(values: list[str]) -> list[str]:
    if set(values) - set(roles.OPS_ROLES):
        raise invalid("OPS_ROLE_UNKNOWN", "운영 역할을 다시 골라 주세요.", "opsRoles")
    return [r for r in roles.OPS_ROLES if r in set(values)]


@router.put("/users/{user_ref}")
async def change_user(
    user_ref: str,
    body: PermissionChange,
    actor: AccountManagerActor,
    db: DB,
    locale: Locale,
) -> JSONResponse:
    """API-ADM-AUTH-02. 바꾼 권한은 그 사용자의 다음 요청부터 서버가 검사한다"""
    row = await owned(db, actor.tenant, user_ref)
    if row.subject == actor.subject:
        # 자기 승격 금지. 자기 계정의 권한은 다른 계정관리자가 바꾼다
        raise AppException(
            "SELF_PERMISSION_CHANGE", "자기 계정의 권한은 바꿀 수 없습니다.", 403
        )
    if row.version != body.expectedVersion:
        raise AppException(
            "VERSION_CONFLICT",
            "다른 관리자가 먼저 바꿨습니다. 최신 값을 다시 불러와 주세요.",
            409,
        )
    service = row.role in roles.SERVICE_ROLES
    if not service and body.role is not None:
        raise invalid("ROLE_FIXED", "운영 전용 계정의 역할은 바꿀 수 없습니다.", "role")
    role = (body.role or row.role) if service else row.role
    position = body.position if role == "clinician" else None
    if role == "clinician" and position is None:
        raise invalid("POSITION_REQUIRED", "진료 직위를 골라 주세요.", "position")
    exception = body.approveException if role == "clinician" else None
    ops = [r for r in roles.OPS_ROLES if r in (row.ops_roles or [])]
    if body.opsRoles is not None and ops_choice(body.opsRoles) != ops:
        raise invalid(
            "OPS_ROLES_ELSEWHERE",
            "운영 역할은 '운영 역할과 권한 범위'에서 사유와 함께 바꿔 주세요.",
            "opsRoles",
        )
    if body.scopes.dualConsole and (
        not actor.applied.dual_role_console or not service or not ops
    ):
        raise invalid(
            "DUAL_ROLE_DISABLED",
            "병원 설정에서 겸임 계정의 운영콘솔 열기를 쓰지 않아 이 계정은 운영콘솔에 "
            "들어갈 수 없습니다. 운영 업무는 운영 전용 계정을 만들어 주세요.",
            "scopes",
        )
    if body.scopes.deptIntakeView and not actor.applied.dept_intake_view:
        raise invalid(
            "DEPT_VIEW_DISABLED",
            "병원 설정에서 부서 문서 접수 건 조회를 켜야 고를 수 있습니다.",
            "scopes",
        )
    on = accounts.today()
    wanted = body.supervisors if needs_supervisor(role, position) else []
    current = await open_supervisors(db, actor.tenant, row.subject)
    kept = {s.supervisor: s.ends_on for s in current}
    seen: set[str] = set()
    for link in wanted:
        if link.supervisorRef == row.subject:
            raise invalid(
                "SUPERVISOR_SELF",
                "자기 자신을 담당 교수로 지정할 수 없습니다.",
                "supervisors",
            )
        if link.supervisorRef in seen:
            raise invalid(
                "SUPERVISOR_DUPLICATE", "같은 교수를 두 번 지정했습니다.", "supervisors"
            )
        seen.add(link.supervisorRef)
        if kept.get(link.supervisorRef) == link.endsOn:
            continue
        if not on < link.endsOn <= on + timedelta(settings.mediup_supervision_max_days):
            raise invalid(
                "SUPERVISOR_END_DATE",
                "지정 종료일은 내일부터 1년 안으로 골라 주세요.",
                "supervisors",
            )
        if not await eligible_supervisor(db, actor.tenant, link.supervisorRef):
            raise invalid(
                "SUPERVISOR_NOT_ELIGIBLE",
                "사용 중인 의료진(전문의)만 담당 교수로 지정할 수 있습니다.",
                "supervisors",
            )

    def snapshot() -> dict[str, object]:
        return {
            "role": row.role,
            "position": row.position,
            "approveException": row.approve_exception,
            "opsRoles": list(row.ops_roles or []),
            "dualConsole": row.dual_console,
            "deptIntakeView": row.dept_intake_view,
        }

    before = snapshot()
    row.role = role
    row.position = position
    row.approve_exception = (
        {"value": exception.value, "reason": exception.reason} if exception else None
    )
    row.ops_roles = ops
    row.dual_console = body.scopes.dualConsole
    row.dept_intake_view = body.scopes.deptIntakeView
    value, _ = accounts.approve_state(row, actor.applied)
    row.ceiling = accounts.clinical_ceiling(row.role, value) if service else []
    after = snapshot()
    now = clock.now()
    keep = {link.supervisorRef: link.endsOn for link in wanted}
    for held in current:
        if held.supervisor not in keep:
            held.ended_at = now
            record(
                db, actor, row.subject, "SUPERVISOR_ENDED", supervisor=held.supervisor
            )
        elif held.ends_on != keep[held.supervisor]:
            record(
                db,
                actor,
                row.subject,
                "SUPERVISOR_ASSIGNED",
                supervisor=held.supervisor,
                endsOn=keep[held.supervisor].isoformat(),
                previous=held.ends_on.isoformat(),
            )
            held.ends_on = keep[held.supervisor]
    for ref, ends_on in keep.items():
        if ref not in kept:
            db.add(
                AccountSupervisor(
                    id=str(uuid4()),
                    tenant=actor.tenant,
                    subject=row.subject,
                    supervisor=ref,
                    ends_on=ends_on,
                    created_at=now,
                    actor=actor.ref,
                )
            )
            record(
                db,
                actor,
                row.subject,
                "SUPERVISOR_ASSIGNED",
                supervisor=ref,
                endsOn=ends_on.isoformat(),
            )
    if before != after:
        record(
            db,
            actor,
            row.subject,
            "USER_PERMISSION_CHANGED",
            before=before,
            after=after,
            reason=exception.reason if exception else None,
            request=str(body.requestId),
        )
    if before["approveException"] != after["approveException"]:
        record(
            db,
            actor,
            row.subject,
            "APPROVE_EXCEPTION_SET",
            value=exception.value if exception else None,
            reason=exception.reason if exception else None,
        )
    if before["opsRoles"] != after["opsRoles"] or (
        before["dualConsole"] and not after["dualConsole"]
    ):
        # 운영 권한이 줄면 열려 있던 운영콘솔 세션을 끝낸다(다음 요청부터 00.01)
        await console_sessions.end_for(db, actor.tenant, row.subject)
    row.version += 1
    row.operation = str(body.requestId)
    row.actor = actor.ref
    await db.flush()
    # 의료진이 되면 스캔 폴더를 만든다(03.09a). 의료진에서 벗어나면 폴더 목록에서 빠진다
    await folders.sync(db, actor.tenant, (actor.login, actor.ref), only=[row.subject])
    result = await detail(db, actor, row, locale)
    await db.commit()
    return reply(result)


class Recovery(BaseModel):
    """02.02 [잠금 해제] · [임시 비밀번호 다시 발급](요청 R-11: 사유와 감사)"""

    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(ge=1)
    requestId: UUID
    reason: str = Field(min_length=1, max_length=200)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason")
        return value.strip()


async def recoverable(
    db: AsyncSession, actor: ConsoleActor, user_ref: str, version: int
) -> LocalAccount:
    """02.02 ⑤-7 계정 보안. 본인 비밀번호는 의료진 02.01a 화면 B 에서 바꾼다"""
    row = await owned(db, actor.tenant, user_ref)
    if row.subject == actor.subject:
        raise AppException(
            "SELF_ACTION_NOT_ALLOWED", "내 계정에는 쓸 수 없습니다.", 403
        )
    if row.ops_roles:
        # 운영 역할 계정의 인증정보 복구는 2인 확인 절차(02.05)를 따른다
        raise AppException(
            "OPS_ACCOUNT_RECOVERY",
            "운영 역할이 있는 계정은 병원 절차에 따라 복구합니다.",
            403,
        )
    if row.version != version:
        raise AppException(
            "VERSION_CONFLICT",
            "다른 관리자가 먼저 바꿨습니다. 최신 값을 다시 불러와 주세요.",
            409,
        )
    if row.state == "revoked":
        raise AppException("ACCOUNT_REVOKED", "회수한 계정입니다.", 409)
    return row


async def is_suspended(db: AsyncSession, row: LocalAccount) -> bool:
    control = await db.get(AccountControl, accounts.reference(row))
    return control is not None and control.suspended


@router.post("/users/{user_ref}/unlock")
async def unlock_user(
    user_ref: str, body: Recovery, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """API-ADM-AUTH-03 [잠금 해제](02.02 ⑤-7-1). 비밀번호는 그대로 둔다"""
    row = await recoverable(db, actor, user_ref, body.expectedVersion)
    if not accounts.current(row.hold_until, clock.now()):
        raise AppException("NOT_LOCKED", "잠긴 계정이 아닙니다.", 409)
    row.hold_until = None
    row.failures = 0
    row.version += 1
    row.operation = str(body.requestId)
    row.actor = actor.ref
    record(
        db,
        actor,
        row.subject,
        "ACCOUNT_UNLOCKED",
        reason=body.reason,
        requestId=str(body.requestId),
    )
    await db.commit()
    control = await db.get(AccountControl, accounts.reference(row))
    state = accounts.status(row, control, clock.now())
    return reply({"status": state, "version": row.version})


@router.post("/users/{user_ref}/reissue")
async def reissue_user(
    user_ref: str, body: Recovery, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """API-ADM-AUTH-04 [임시 비밀번호 다시 발급](02.02 ⑤-7-2)

    새 값은 응답에 한 번만 싣고 일방향 값만 남긴다. 이전 비밀번호와 이전 임시
    비밀번호는 바로 못 쓰고, 그 계정의 열린 세션(의료진 · 운영콘솔)은 모두 끝난다.
    잠금도 함께 푼다.
    """
    row = await recoverable(db, actor, user_ref, body.expectedVersion)
    if await is_suspended(db, row):
        raise AppException("ACCOUNT_SUSPENDED", "접근이 중지된 계정입니다.", 409)
    initial = local.temporary_secret()
    until = clock.now() + timedelta(hours=initial_hours(actor.tenant))
    row.password_hash = await local.hash_secret(initial)
    row.state = "temporary"
    row.initial_until = until
    row.hold_until = row.recovery_until = None
    row.recovery_by = None
    row.failures = 0
    row.version += 1
    row.operation = str(body.requestId)
    row.actor = actor.ref
    ended = await console_sessions.revoke_all(db, row)
    record(
        db,
        actor,
        row.subject,
        "TEMP_PASSWORD_REISSUED",
        reason=body.reason,
        hours=initial_hours(actor.tenant),
        requestId=str(body.requestId),
    )
    record(
        db,
        actor,
        row.subject,
        "SESSION_REVOKED",
        count=ended,
        cause="TEMP_PASSWORD_REISSUED",
        requestId=str(body.requestId),
    )
    await db.commit()
    return reply(
        {
            "tempSecret": initial,
            "tempSecretExpiresAt": until.isoformat(),
            "status": accounts.PASSWORD_CHANGE_REQUIRED,
            "version": row.version,
        }
    )


@router.get("/staff")
async def staff(
    actor: AccountManagerActor,
    db: DB,
    q: Annotated[str | None, Query(max_length=80)] = None,
    dept: Annotated[str | None, Query(max_length=80)] = None,
) -> JSONResponse:
    """API-ADM-STAFF-01. 담당 교수로 고를 수 있는 사용 중인 의료진(전문의)"""
    rows = await db.scalars(
        select(LocalAccount)
        .where(
            LocalAccount.tenant == actor.tenant,
            LocalAccount.role == "clinician",
            LocalAccount.position == "SPECIALIST",
            LocalAccount.state == "active",
        )
        .order_by(LocalAccount.display)
    )
    controls = await accounts.controls(db, actor.tenant)
    term = (q or "").strip().casefold()

    def usable(row: LocalAccount) -> bool:
        control = controls.get(accounts.reference(row))
        return local.current(row.expires_at) and not (
            control is not None and control.suspended
        )

    items = [
        {"userRef": r.subject, "name": r.display, "dept": r.department}
        for r in rows
        if usable(r)
        and (not term or term in r.display.casefold() or term in r.login)
        and (not dept or r.department == dept)
    ]
    return reply({"staff": items})


# ---------------------------------------------------------------- 02.05


class CreateUser(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    loginId: str = Field(min_length=1, max_length=64)
    name: Annotated[Line, StringConstraints(min_length=1, max_length=80)]
    role: Literal["clinician", "support", "intake", "ops"]
    opsRoles: list[str] = Field(default_factory=list, max_length=5)
    dept: Annotated[Line, StringConstraints(max_length=80)] | None = None
    clinicalRank: Literal["SPECIALIST", "RESIDENT"] | None = None
    validUntil: date | None = None
    requestId: UUID


@router.get("/user-form")
async def user_form(actor: AccountManagerActor, db: DB) -> JSONResponse:
    """02.05 입력 선택지: 소속 진료과, 유효기간, 겸임 허용"""
    rows = await tenant_rows(db, actor.tenant)
    return reply(
        {
            "departments": departments(
                rows, await folders.dept_names(db, actor.tenant)
            ),
            "validityDays": settings.mediup_account_validity_days,
            "dualRoleConsole": actor.applied.dual_role_console,
            "opsRoles": list(roles.OPS_ROLES),
            "initialHours": initial_hours(actor.tenant),
        }
    )


async def scan_folder(
    db: AsyncSession, actor: ConsoleActor, row: LocalAccount
) -> dict[str, str] | None:
    """02.05 발급 결과 줄: 계정과 함께 만든 스캔 폴더(03.09a, TEST-ACCOUNT-02)"""
    results = await folders.sync(
        db, actor.tenant, (actor.login, actor.ref), only=[row.subject]
    )
    if not results:
        return None
    first = results[0].folder
    failed = any(r.folder.status != folders.CREATED for r in results)
    return {
        "status": folders.FAILED if failed else folders.CREATED,
        "path": folders.relative(first.dept, first.folder_name),
    }


@router.post("/users")
async def create_user(
    body: CreateUser, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """API-ADM-USER-02. 초기 인증정보는 응답에 한 번만 싣고 어디에도 남기지 않는다"""
    if not LOGIN_PATTERN.fullmatch(body.loginId):
        raise invalid(
            "LOGIN_ID_FORMAT",
            "아이디는 영문, 숫자, 마침표, 밑줄, 하이픈만 쓸 수 있습니다.",
            "loginId",
        )
    ops = ops_choice(body.opsRoles)
    service = body.role != "ops"
    if not service and not ops:
        raise invalid("OPS_ROLE_REQUIRED", "운영 역할을 골라 주세요.", "opsRoles")
    if service and ops and not actor.applied.dual_role_console:
        raise invalid(
            "DUAL_ROLE_DISABLED",
            "겸임 계정의 운영콘솔 열기를 쓰지 않는 병원입니다. "
            "운영 업무용 계정은 따로 만들어 주세요.",
            "opsRoles",
        )
    rows = await tenant_rows(db, actor.tenant)
    if body.role in ("clinician", "support") and not body.dept:
        raise invalid("DEPT_REQUIRED", "소속을 골라 주세요.", "dept")
    extra = await folders.dept_names(db, actor.tenant)
    if body.dept and body.dept not in departments(rows, extra):
        raise invalid("DEPT_UNKNOWN", "소속을 목록에서 골라 주세요.", "dept")
    if body.role == "clinician" and body.clinicalRank is None:
        raise invalid("POSITION_REQUIRED", "진료 직위를 골라 주세요.", "clinicalRank")
    on = accounts.today()
    longest = max(settings.mediup_account_validity_days, default=0)
    # 02.05 유효기간은 필수다. 비어 있으면 끝이 없는 계정이 생긴다
    if body.validUntil is None:
        raise invalid("VALIDITY_REQUIRED", "계정 유효기간을 골라 주세요.", "validUntil")
    if not on < body.validUntil <= on + timedelta(longest):
        raise invalid(
            "VALIDITY_RANGE", "유효기간을 목록에서 골라 주세요.", "validUntil"
        )
    if await db.scalar(
        select(LocalAccount.subject).where(
            LocalAccount.tenant == actor.tenant,
            LocalAccount.issue_request == str(body.requestId),
        )
    ):
        # 같은 요청을 두 번 보냈다. 초기 인증정보를 다시 보여 주지 않는다
        raise AppException(
            "REQUEST_REPLAYED",
            "이미 처리한 요청입니다. 계정 목록을 확인해 주세요.",
            409,
        )
    login_id = body.loginId.casefold()
    if any(r.login == login_id for r in rows):
        raise AppException("LOGIN_ID_EXISTS", "이미 쓰는 아이디입니다.", 409)
    now = clock.now()
    initial = local.temporary_secret()
    until = now + timedelta(hours=initial_hours(actor.tenant))
    row = LocalAccount(
        tenant=actor.tenant,
        login=login_id,
        subject="u_" + uuid4().hex,
        issue_request=str(body.requestId),
        display=body.name,
        department=body.dept or None,
        role=body.role if service else roles.NO_SERVICE,
        position=body.clinicalRank if body.role == "clinician" else None,
        ops_roles=ops,
        extra_permissions=[],
        dual_console=False,
        dept_intake_view=False,
        ceiling=[],
        password_hash=await local.hash_secret(initial),
        credential_tag="local:" + uuid4().hex,
        state="temporary",
        initial_until=until,
        expires_at=datetime.combine(body.validUntil, datetime.max.time(), clock.zone())
        if body.validUntil
        else None,
        version=1,
        failures=0,
        operation=str(body.requestId),
        actor=actor.ref,
        created_at=now,
    )
    value, _ = accounts.approve_state(row, actor.applied)
    row.ceiling = accounts.clinical_ceiling(row.role, value) if service else []
    db.add(row)
    record(
        db,
        actor,
        row.subject,
        "USER_CREATED",
        audit_log.CREATE,
        role=row.role,
        opsRoles=ops,
        dept=row.department,
        position=row.position,
    )
    record(
        db,
        actor,
        row.subject,
        "TEMP_PASSWORD_ISSUED",
        hours=initial_hours(actor.tenant),
    )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise AppException("LOGIN_ID_EXISTS", "이미 쓰는 아이디입니다.", 409) from None
    folder = await scan_folder(db, actor, row)
    await db.commit()
    return reply(
        {
            "userRef": row.subject,
            "loginId": row.login,
            "name": row.display,
            "tempSecret": initial,
            "tempSecretExpiresAt": until.isoformat(),
            # 자동 인입 병원의 의료진 계정만. 그 밖에는 결과 줄을 그리지 않는다
            "folder": folder,
            "needsSupervisor": needs_supervisor(row.role, row.position),
        },
        201,
    )
