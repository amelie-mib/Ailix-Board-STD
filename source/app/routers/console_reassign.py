"""운영콘솔 담당 의료진 재지정 API (ADM 02.06). 실제 경로는 docs/api-map.md

의료진이 보낸 담당 변경 요청과 접근이 중지된 의료진의 '담당 재지정 대기' 건을
새 담당에게 넘긴다. 접수 번호, 경로, 진료 예정일, 담당자 이름만 내보낸다.
문서 내용은 열지 않는다.
"""

from datetime import UTC, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import ColumnElement, and_, or_, select, update

from app.config import settings
from app.dependencies.console import AccountManagerActor, ConsoleActor
from app.exceptions import AppException
from app.models.case_assignments import AssignmentRequest, CaseAssignment
from app.models.mediup import Case, CaseState
from app.routers.console_accounts import DB, Line, record, reply
from app.services import clock
from app.services.console import accounts
from app.services.console import reassign as rules
from app.services.mediup import assignment_change, cases

router = APIRouter(prefix="/api/v1/console/assignments", include_in_schema=False)


def scope(tenant: str) -> ColumnElement[bool]:
    return and_(
        Case.state.in_([CaseState.OPEN, CaseState.SEALED]),
        or_(
            Case.clinician_ref.startswith(f"person:{tenant}:", autoescape=True),
            Case.clinician_ref == assignment_change.held(tenant),
        ),
        Case.id.not_in(cases.deletion_requested_ids()),
    )


async def open_requests(db: DB, tenant: str) -> dict[int, AssignmentRequest]:
    rows = await db.scalars(
        select(AssignmentRequest).where(
            AssignmentRequest.tenant == tenant,
            AssignmentRequest.state == rules.OPEN,
        )
    )
    return {r.case_id: r for r in rows}


async def pending_sources(db: DB, tenant: str) -> dict[int, CaseAssignment]:
    """재지정 대기 건마다 그 상태로 만든 마지막 기록(이전 담당과 사유)"""
    rows = await db.scalars(
        select(CaseAssignment)
        .join(Case, Case.id == CaseAssignment.case_id)
        .where(
            Case.clinician_ref == assignment_change.held(tenant),
            Case.state.in_([CaseState.OPEN, CaseState.SEALED]),
            Case.id.not_in(cases.deletion_requested_ids()),
            CaseAssignment.revision == Case.assignment_revision,
            CaseAssignment.to_ref.is_(None),
        )
    )
    return {r.case_id: r for r in rows}


@router.get("")
async def board(
    actor: AccountManagerActor,
    db: DB,
    type: Annotated[Literal["REQUEST", "REASSIGN_PENDING"], Query()] = "REQUEST",
) -> JSONResponse:
    """API-ADM-ASSIGN-01 GET. 요약 타일 수와 고른 표의 줄"""
    tenant = actor.tenant
    today = accounts.today()
    requests = await open_requests(db, tenant)
    pending = await pending_sources(db, tenant)
    ids = set(requests) | set(pending)
    rows = (
        {
            c.id: c
            for c in await db.scalars(
                select(Case).where(scope(tenant), Case.id.in_(ids))
            )
        }
        if ids
        else {}
    )
    requests = {k: v for k, v in requests.items() if k in rows}
    pending = {k: v for k, v in pending.items() if k in rows and k not in requests}
    everyone = await rules.people(db, tenant)
    available = await rules.clinicians(db, tenant)

    def who(reference: str | None) -> dict[str, object] | None:
        person = everyone.get(rules.subject_of(reference, tenant) or "")
        return person.view() if person else None

    def base(case: Case) -> dict[str, object]:
        return {
            "caseRef": case.public_id,
            "displayNo": case.display_no,
            "intakeChannel": rules.channel(case),
            "uploaderRole": rules.uploader_role(case, tenant, everyone),
            "visitDate": case.visit_date.isoformat() if case.visit_date else None,
            "unassignAllowed": rules.unassign_allowed(case, tenant, everyone),
            "version": case.assignment_revision,
        }

    items: list[dict[str, object]] = []
    if type == "REQUEST":
        for case_id, req in requests.items():
            case = rows[case_id]
            wanted = rules.subject_of(req.requested_ref, tenant)
            requested = who(req.requested_ref)
            items.append(
                {
                    **base(case),
                    "requestRef": req.id,
                    "currentAssignee": who(case.clinician_ref),
                    "reason": req.reason,
                    "memo": req.memo,
                    "requestedAssignee": (
                        {**requested, "available": wanted in available}
                        if requested
                        else None
                    ),
                }
            )
    else:
        for case_id, entry in pending.items():
            items.append(
                {
                    **base(rows[case_id]),
                    "currentAssignee": who(entry.from_ref),
                    "reason": entry.reason,
                }
            )
    order = {c.public_id: rules.order_key(c, today) for c in rows.values()}
    items.sort(key=lambda item: order[str(item["caseRef"])])
    previous = {rules.subject_of(e.from_ref, tenant) for e in pending.values()} - {None}
    body = {
        "type": type,
        "counts": {
            "requests": len(requests),
            "todayRequests": sum(1 for k in requests if rows[k].visit_date == today),
            "pending": len(pending),
            "suspendedAccounts": len(previous),
        },
        "items": items,
        "undoSeconds": settings.mediup_reassign_undo_seconds,
    }
    await db.commit()
    return reply(body)


@router.get("/clinicians")
async def choices(actor: AccountManagerActor, db: DB) -> JSONResponse:
    """02.06 ⑤ 넘겨받을 의료진: 같은 병원 사용 중 의료진(이름, 진료과)"""
    everyone = await rules.people(db, actor.tenant)
    available = await rules.clinicians(db, actor.tenant)
    people = sorted(
        (everyone[s].view() for s in available if s in everyone),
        key=lambda p: (str(p["name"]), str(p["userRef"])),
    )
    await db.commit()
    return reply({"clinicians": people})


async def locked_case(db: DB, tenant: str, case_ref: str) -> Case:
    # 의료진 쓰기와 같은 case 행 잠금(SQLite 포함)
    found = (
        await db.execute(
            update(Case)
            .where(scope(tenant), Case.public_id == case_ref)
            .values(state=Case.state, updated_at=Case.updated_at)
            .returning(Case.id)
        )
    ).first()
    if not found:
        raise AppException(
            "ASSIGNMENT_NOT_FOUND", "처리할 문서 접수 건을 찾을 수 없습니다.", 404
        )
    case = await db.get(Case, found.id, populate_existing=True)
    assert case is not None
    return case


def changed() -> AppException:
    return AppException(
        "ASSIGNMENT_CHANGED",
        "다른 관리자가 먼저 처리했습니다. 목록을 다시 불러와 주세요.",
        409,
    )


async def replay(
    db: DB, actor: ConsoleActor, case: Case, operation: str
) -> CaseAssignment | None:
    row: CaseAssignment | None = await db.scalar(
        select(CaseAssignment).where(
            CaseAssignment.case_id == case.id,
            CaseAssignment.manager_ref == actor.ref,
            CaseAssignment.operation_id == operation,
        )
    )
    return row


class Reassign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    newAssigneeRef: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    expectedVersion: int = Field(ge=0)
    requestId: UUID
    # 재지정 대기 건만: 퇴사에 따른 인계 · 휴직 · 진료과 이동 · 기타
    reason: Literal["DEPARTURE_HANDOVER", "LEAVE", "DEPT_MOVE", "OTHER"] | None = None


def receipt(case: Case, entry: CaseAssignment, name: str | None) -> dict[str, object]:
    until = entry.at.replace(tzinfo=entry.at.tzinfo or UTC) + timedelta(
        seconds=settings.mediup_reassign_undo_seconds
    )
    return {
        "caseRef": case.public_id,
        "displayNo": case.display_no,
        "newAssignee": name,
        "operationId": entry.operation_id,
        "version": entry.revision,
        "undoUntil": until.isoformat(),
    }


@router.post("/{case_ref}/reassign")
async def reassign(
    case_ref: str, body: Reassign, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """API-ADM-ASSIGN-01 POST reassign. 확인 대화상자 없이 실행하고 되돌리기를 준다"""
    tenant = actor.tenant
    case = await locked_case(db, tenant, case_ref)
    operation = str(body.requestId)
    everyone = await rules.people(db, tenant)
    target_person = everyone.get(body.newAssigneeRef)
    old = await replay(db, actor, case, operation)
    if old:
        if old.to_ref != f"person:{tenant}:{body.newAssigneeRef}":
            raise AppException(
                "ASSIGNMENT_REQUEST_REUSED", "다른 요청에 사용한 처리번호입니다.", 409
            )
        saved = receipt(case, old, target_person.name if target_person else None)
        await db.commit()
        return reply(saved)
    if body.expectedVersion != case.assignment_revision:
        raise changed()
    request = (await open_requests(db, tenant)).get(case.id)
    held = case.clinician_ref == assignment_change.held(tenant)
    if request is None and not held:
        raise changed()
    target = (await rules.clinicians(db, tenant)).get(body.newAssigneeRef)
    if target is None or case.clinician_ref == target.reference:
        raise AppException(
            "ASSIGNMENT_TARGET_INVALID",
            "같은 병원의 사용 중인 다른 의료진을 골라 주세요.",
            422,
        )
    reason = request.reason if request else (body.reason or "OTHER")
    previous = case.clinician_ref or assignment_change.held(tenant)
    entry = await assignment_change.apply(
        db,
        tenant=tenant,
        case_id=case.id,
        case_ref=case.public_id,
        previous=previous,
        revision=case.assignment_revision + 1,
        target=target,
        manager=actor.ref,
        operation=operation,
        reason=reason,
    )
    if request:
        request.state = rules.DONE
        request.decided_at = clock.now()
        request.decided_by = actor.ref
    record(
        db,
        actor,
        case.public_id,
        "ASSIGNEE_CHANGED",
        previous=previous,
        assignee=target.reference,
        reason=reason,
        source="REQUEST" if request else "REASSIGN_PENDING",
        requestId=operation,
    )
    await db.flush()
    await db.refresh(entry)
    saved = receipt(case, entry, target_person.name if target_person else None)
    await db.commit()
    return reply(saved)


class Undo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operationId: UUID
    requestId: UUID


@router.post("/{case_ref}/undo")
async def undo(
    case_ref: str, body: Undo, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """02.06 ⑥ [되돌리기]. 같은 관리자가 정해진 시간 안에, 그사이 바뀌지 않은 건만"""
    tenant = actor.tenant
    case = await locked_case(db, tenant, case_ref)
    entry = await replay(db, actor, case, str(body.operationId))
    if entry is None or entry.to_ref is None:
        raise AppException("UNDO_NOT_FOUND", "되돌릴 처리를 찾을 수 없습니다.", 404)
    at = entry.at.replace(tzinfo=entry.at.tzinfo or UTC)
    limit = timedelta(seconds=settings.mediup_reassign_undo_seconds)
    if case.assignment_revision != entry.revision or clock.now() - at > limit:
        raise AppException(
            "UNDO_EXPIRED",
            "되돌릴 수 있는 시간이 지났거나 담당이 다시 바뀌었습니다.",
            409,
        )
    subject = rules.subject_of(entry.from_ref, tenant)
    back = (await rules.clinicians(db, tenant)).get(subject or "") if subject else None
    if subject and back is None:
        raise AppException(
            "UNDO_EXPIRED",
            "되돌릴 수 있는 시간이 지났거나 담당이 다시 바뀌었습니다.",
            409,
        )
    await assignment_change.apply(
        db,
        tenant=tenant,
        case_id=case.id,
        case_ref=case.public_id,
        previous=entry.to_ref,
        revision=case.assignment_revision + 1,
        target=back,
        manager=actor.ref,
        operation=str(body.requestId),
        reason="UNDO",
    )
    request = await db.scalar(
        select(AssignmentRequest)
        .where(
            AssignmentRequest.case_id == case.id,
            AssignmentRequest.state == rules.DONE,
            AssignmentRequest.decided_by == actor.ref,
        )
        .order_by(AssignmentRequest.decided_at.desc())
        .limit(1)
    )
    if request is not None and back is not None:
        request.state = rules.OPEN
        request.decided_at = None
        request.decided_by = None
    record(
        db,
        actor,
        case.public_id,
        "ASSIGNEE_CHANGED",
        previous=entry.to_ref,
        assignee=entry.from_ref,
        reason="UNDO",
        undoOf=entry.operation_id,
        requestId=str(body.requestId),
    )
    await db.commit()
    return reply({"caseRef": case.public_id, "displayNo": case.display_no})


class Unassign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(ge=0)
    requestId: UUID


@router.post("/{case_ref}/unassign")
async def unassign(
    case_ref: str, body: Unassign, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """POST unassign. 서버가 unassignAllowed 를 다시 검사한다(02.06 ⑦-1)"""
    tenant = actor.tenant
    case = await locked_case(db, tenant, case_ref)
    everyone = await rules.people(db, tenant)
    if not rules.unassign_allowed(case, tenant, everyone):
        record(
            db,
            actor,
            case.public_id,
            "ASSIGNEE_UNSET",
            outcome="REFUSED",
            intakeChannel=rules.channel(case),
            requestId=str(body.requestId),
        )
        await db.commit()
        raise AppException(
            "UNASSIGN_NOT_ALLOWED",
            "직접 올린 접수 건은 담당 미지정으로 되돌릴 수 없습니다. "
            "넘겨받을 의료진을 골라 주세요.",
            422,
        )
    operation = str(body.requestId)
    if await replay(db, actor, case, operation):
        await db.commit()
        return reply(shown_to(case, tenant, everyone))
    if body.expectedVersion != case.assignment_revision:
        raise changed()
    request = (await open_requests(db, tenant)).get(case.id)
    if request is None and case.clinician_ref != assignment_change.held(tenant):
        raise changed()
    previous = case.clinician_ref or assignment_change.held(tenant)
    await assignment_change.apply(
        db,
        tenant=tenant,
        case_id=case.id,
        case_ref=case.public_id,
        previous=previous,
        revision=case.assignment_revision + 1,
        target=None,
        manager=actor.ref,
        operation=operation,
        reason="UNSET",
        parked=assignment_change.released(tenant),
    )
    if request:
        request.state = rules.UNSET
        request.decided_at = clock.now()
        request.decided_by = actor.ref
    record(
        db,
        actor,
        case.public_id,
        "ASSIGNEE_UNSET",
        outcome="DONE",
        previous=previous,
        intakeChannel=rules.channel(case),
        requestId=operation,
    )
    body_out = shown_to(case, tenant, everyone)
    await db.commit()
    return reply(body_out)


def shown_to(
    case: Case, tenant: str, everyone: dict[str, rules.Person]
) -> dict[str, object]:
    """되돌린 건이 보이는 곳: 대리 접수는 접수한 사람, 자동 인입은 담당 부서(03.09 ⑤)"""
    person = everyone.get(rules.subject_of(case.receipt_ref, tenant) or "")
    return {
        "caseRef": case.public_id,
        "displayNo": case.display_no,
        "shownTo": person.name if person else case.intake_department,
    }


class Reject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[Line, StringConstraints(min_length=1, max_length=200)]
    requestId: UUID


@router.post("/{case_ref}/reject")
async def reject(
    case_ref: str, body: Reject, actor: AccountManagerActor, db: DB
) -> JSONResponse:
    """POST reject. 반려 사유는 요청한 의료진에게 7일 동안 보인다"""
    tenant = actor.tenant
    case = await locked_case(db, tenant, case_ref)
    request = (await open_requests(db, tenant)).get(case.id)
    if request is None:
        raise changed()
    request.state = rules.REJECTED
    request.reject_reason = body.reason
    request.decided_at = clock.now()
    request.decided_by = actor.ref
    record(
        db,
        actor,
        case.public_id,
        "ASSIGNEE_CHANGE_REJECTED",
        reason=body.reason,
        requester=request.requester_ref,
        requestId=str(body.requestId),
    )
    await db.commit()
    return reply({"caseRef": case.public_id, "displayNo": case.display_no})
