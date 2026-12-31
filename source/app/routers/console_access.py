"""운영콘솔 접근 중지와 로그인 종료 API (ADM 02.03). 실제 경로는 docs/api-map.md

접근 중지는 계정만 막는다. 환자 문서와 접수 건은 지우지 않고,
이 사용자가 담당하던 접수 건은 '담당 재지정 대기'로 바꿔 02.06 에서 새 담당에게 넘긴다.
내용은 열지 않는다.
"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, CursorResult, func, or_, select, update

from app.dependencies.console import AccountManagerActor, ConsoleActor
from app.exceptions import AppException
from app.i18n import text
from app.models.account_control import AccountControl
from app.models.case_assignments import AssignmentRequest
from app.models.clinical_session import ClinicalSession
from app.models.console import AccountSupervisor, ConsoleSession
from app.models.consultation import Consultation
from app.models.local_account import LocalAccount
from app.models.mediup import Case, CaseState
from app.routers.console_accounts import (
    DB,
    Locale,
    other_managers,
    owned,
    record,
    reply,
)
from app.services import clock
from app.services.console import accounts, folders, roles
from app.services.console import sessions as console_sessions
from app.services.mediup import account_access, assignment_change, cases

router = APIRouter(prefix="/api/v1/console", include_in_schema=False)

# 02.03 ⑥ 사유(필수)
REASONS = ("DEPARTURE", "LEAVE", "ROLE_CHANGE", "SECURITY", "OTHER")
Reason = Literal["DEPARTURE", "LEAVE", "ROLE_CHANGE", "SECURITY", "OTHER"]


def assigned(reference: str) -> tuple[ColumnElement[bool], ...]:
    """이 사용자가 담당하는 열린 접수 건. 삭제 요청된 건은 빼고 센다"""
    return (
        Case.clinician_ref == reference,
        Case.state.in_([CaseState.OPEN, CaseState.SEALED]),
        Case.id.not_in(cases.deletion_requested_ids()),
    )


def supervising(row: LocalAccount) -> tuple[ColumnElement[bool], ...]:
    return (
        AccountSupervisor.tenant == row.tenant,
        AccountSupervisor.supervisor == row.subject,
        AccountSupervisor.ended_at.is_(None),
    )


async def blocked(db: DB, actor: ConsoleActor, row: LocalAccount) -> str | None:
    if row.subject == actor.subject:
        return "SELF"
    if roles.ACCOUNTS in (row.ops_roles or []) and not await other_managers(
        db, actor.tenant, row.subject
    ):
        return "LAST_ACCOUNT_MANAGER"
    return None


@router.get("/users/{user_ref}/access-stop")
async def preview(
    user_ref: str, actor: AccountManagerActor, db: DB, locale: Locale
) -> JSONResponse:
    """02.03 확인 전. 로그인 상태는 서버가 지금 확인한 결과와 그 시각이다"""
    row = await owned(db, actor.tenant, user_ref)
    reference = accounts.reference(row)
    now = clock.now()
    control = await db.get(AccountControl, reference)
    clinical = await db.scalar(
        select(func.count(ClinicalSession.token_hash)).where(
            ClinicalSession.subject == reference, ClinicalSession.expires_at > now
        )
    )
    console = await db.scalar(
        select(func.count(ConsoleSession.token_hash)).where(
            ConsoleSession.tenant == actor.tenant,
            ConsoleSession.subject == row.subject,
            ConsoleSession.expires_at > now,
        )
    )
    pending = await db.scalar(select(func.count(Case.id)).where(*assigned(reference)))
    supervisees = await db.scalar(
        select(func.count(AccountSupervisor.id)).where(*supervising(row))
    )
    body = {
        "userRef": row.subject,
        "name": row.display,
        "loginId": row.login,
        "dept": row.department,
        "service": accounts.service_text(row, locale),
        # 02.03 ② 계정 타일 '외과 / 의료진'. 직위는 붙이지 않는다
        "roleLabel": (
            text(accounts.SERVICE_LABEL[row.role], locale)
            if row.role in accounts.SERVICE_LABEL
            else accounts.role_text(row, None, locale, now.date())
        ),
        "opsRoles": [r for r in roles.OPS_ROLES if r in (row.ops_roles or [])],
        "status": accounts.status(row, control, now),
        "blocked": await blocked(db, actor, row),
        "sessions": {
            "count": (clinical or 0) + (console or 0),
            "checkedAt": now.isoformat(),
        },
        "pendingCases": pending or 0,
        "supervisees": supervisees or 0,
        "reasons": list(REASONS),
    }
    await db.commit()
    return reply(body)


class Suspend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Reason
    requestId: UUID


async def revoke_sessions(db: DB, row: LocalAccount) -> int:
    return await console_sessions.revoke_all(db, row)


async def hold_cases(
    db: DB, actor: ConsoleActor, row: LocalAccount, body: Suspend
) -> int:
    """담당 접수 건을 '담당 재지정 대기'로. 인계와 같은 행 잠금 순서(오름차순)"""
    reference = accounts.reference(row)
    ids = list(
        await db.scalars(select(Case.id).where(*assigned(reference)).order_by(Case.id))
    )
    held = 0
    for cid in ids:
        current = (
            await db.execute(
                update(Case)
                .where(Case.id == cid, *assigned(reference))
                .values(state=Case.state, updated_at=Case.updated_at)
                .returning(Case.public_id, Case.assignment_revision)
            )
        ).first()
        if not current:
            continue
        await assignment_change.apply(
            db,
            tenant=actor.tenant,
            case_id=cid,
            case_ref=current.public_id,
            previous=reference,
            revision=current.assignment_revision + 1,
            target=None,
            manager=actor.ref,
            operation=str(body.requestId),
            reason=body.reason,
        )
        held += 1
    if ids:
        # 이 사용자가 보낸 담당 변경 요청은 닫고 '담당 재지정 대기'에서 처리한다
        await db.execute(
            update(AssignmentRequest)
            .where(
                AssignmentRequest.case_id.in_(ids),
                AssignmentRequest.state == "OPEN",
            )
            .values(state="CLOSED", decided_at=clock.now(), decided_by=actor.ref)
            .execution_options(synchronize_session=False)
        )
    return held


@router.post("/users/{user_ref}/suspend")
async def suspend(
    user_ref: str, body: Suspend, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """API-ADM-AUTH-03 접근 중지. 새 로그인과 보호 요청은 바로 막힌다"""
    row = await owned(db, actor.tenant, user_ref)
    reason = await blocked(db, actor, row)
    if reason == "SELF":
        raise AppException("SELF_SUSPEND", "본인 계정은 중지할 수 없습니다.", 403)
    if reason == "LAST_ACCOUNT_MANAGER":
        raise AppException(
            "LAST_ACCOUNT_MANAGER",
            "마지막 계정관리자의 권한은 회수할 수 없습니다.",
            409,
        )
    reference = accounts.reference(row)
    control = await account_access.lock_account(db, reference)
    request = str(body.requestId)
    if control.suspended and control.last_request == request:
        # 같은 요청을 다시 보냈다. 처음 결과를 그대로 돌려준다
        if control.manager != actor.ref or control.reason != body.reason:
            raise AppException(
                "ACCOUNT_REQUEST_CONFLICT", "다른 변경에 사용한 요청번호입니다.", 409
            )
        effects = control.effects or {}
        await db.commit()
        return reply(outcome(effects))
    if control.suspended or row.state == "revoked":
        raise AppException("ALREADY_SUSPENDED", "이미 접근이 중지된 계정입니다.", 409)
    sessions = await revoke_sessions(db, row)
    consultations = await db.execute(
        update(Consultation)
        .where(
            or_(Consultation.owner == reference, Consultation.recipient == reference),
            Consultation.state.in_(["accepted", "pending"]),
        )
        .values(state="revoked", checked_version=None)
        .execution_options(synchronize_session=False)
    )
    assert isinstance(consultations, CursorResult)
    pending = await hold_cases(db, actor, row, body)
    now = clock.now()
    links = list(await db.scalars(select(AccountSupervisor).where(*supervising(row))))
    for link in links:
        # 담당 교수 지정이 끝나 다음 조회부터 그 전공의 · 진료지원 계정 목록에서 빠진다
        link.ended_at = now
        record(
            db,
            actor,
            link.subject,
            "SUPERVISOR_ENDED",
            supervisor=row.subject,
            cause="USER_SUSPENDED",
            requestId=request,
        )
    effects = {
        "sessionsRevoked": sessions,
        "pendingCases": pending,
        "superviseesEnded": len(links),
        "consultationsRevoked": consultations.rowcount or 0,
    }
    control.suspended = True
    control.version += 1
    control.reason = body.reason
    control.manager = actor.ref
    control.last_request = request
    control.changed_at = now
    control.effects = effects
    row.version += 1
    # 스캔 폴더는 지우지 않고 비활성, 진료과 기본 담당이면 '정하지 않음'(03.09a, Q-37)
    who = (actor.login, actor.ref)
    await db.flush()
    await folders.sync(db, actor.tenant, who, only=[row.subject])
    await folders.clear_assignee(db, actor.tenant, reference, who, "USER_SUSPENDED")
    record(
        db,
        actor,
        row.subject,
        "USER_SUSPENDED",
        reason=body.reason,
        result=effects,
        requestId=request,
    )
    record(
        db,
        actor,
        row.subject,
        "SESSION_REVOKED",
        count=sessions,
        cause="USER_SUSPENDED",
        requestId=request,
    )
    await db.commit()
    return reply(outcome(effects))


def outcome(effects: dict[str, int]) -> dict[str, object]:
    pending = effects.get("pendingCases", 0)
    return {
        "sessionsRevoked": effects.get("sessionsRevoked", 0),
        "pendingCases": pending,
        "superviseesEnded": effects.get("superviseesEnded", 0),
        # 02.03 ⑧ 완료 뒤 재지정 대기 접수 건이 있으면 02.06, 없으면 02.01
        "next": (
            "/console/reassign?type=REASSIGN_PENDING"
            if pending
            else "/console/accounts"
        ),
    }
