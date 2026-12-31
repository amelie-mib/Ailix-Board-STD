"""의료진 담당 변경 요청 API (의료진 03.01 ⑭, 운영콘솔 ADM 02.06 이 처리한다).

의료진 화면은 이번 범위가 아니라 서버만 둔다. 지금 담당인 의료진만 요청하고,
처리 결과는 '담당 변경 요청 중' · '담당 변경 요청 반려'(사유 7일)로 읽는다.
실제 경로는 docs/api-map.md
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clinical_credentials import Clinician
from app.dependencies.mediup_access import require_clinician
from app.exceptions import AppException
from app.models import get_db
from app.models.case_assignments import AssignmentRequest
from app.models.mediup import Case, CaseState
from app.routers.mediup_ui import require_mediup
from app.services import audit_log
from app.services.console import reassign as rules
from app.services.mediup import account_access

router = APIRouter(
    prefix="/api/v1/cases", tags=["MediUp 접수"], dependencies=[Depends(require_mediup)]
)
DB = Annotated[AsyncSession, Depends(get_db)]
NO_STORE = {"Cache-Control": "private, no-store"}
Memo = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$"
    ),
]


async def owned_case(db: DB, person: Clinician, case_ref: str) -> Case:
    case = await db.scalar(
        select(Case).where(
            Case.public_id == case_ref,
            Case.clinician_ref == person.reference,
            Case.state.in_([CaseState.OPEN, CaseState.SEALED]),
        )
    )
    if case is None:
        raise AppException("CASE_NOT_FOUND", "접수를 찾을 수 없습니다.", 404)
    return case


def view(row: AssignmentRequest | None, now: datetime) -> dict[str, object]:
    if row is None:
        return {"state": None}
    body: dict[str, object] = {
        "state": row.state,
        "reason": row.reason,
        "memo": row.memo,
        "requestedAt": row.created_at.isoformat(),
    }
    if row.state == rules.REJECTED and row.decided_at is not None:
        decided = row.decided_at.replace(tzinfo=row.decided_at.tzinfo or UTC)
        if now - decided <= timedelta(days=rules.REJECT_VISIBLE_DAYS):
            body["rejectReason"] = row.reject_reason
            body["decidedAt"] = decided.isoformat()
        else:
            return {"state": None}
    return body


async def latest(db: DB, person: Clinician, case: Case) -> AssignmentRequest | None:
    row: AssignmentRequest | None = await db.scalar(
        select(AssignmentRequest)
        .where(
            AssignmentRequest.case_id == case.id,
            AssignmentRequest.requester_ref == person.reference,
        )
        .order_by(AssignmentRequest.created_at.desc())
        .limit(1)
    )
    return row


@router.get("/{case_ref}/assignment-request")
async def read_request(
    case_ref: str, db: DB, person: Clinician = Depends(require_clinician)
) -> JSONResponse:
    """의료진 03.01: '담당 변경 요청 중' · '담당 변경 요청 반려'와 '사유 보기'(7일)"""
    person = await account_access.effective(db, person)
    case = await owned_case(db, person, case_ref)
    body = view(await latest(db, person, case), datetime.now(UTC))
    await db.commit()
    return JSONResponse(body, headers=NO_STORE)


class RequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Literal["NOT_MY_PATIENT", "OTHER_DOCTOR", "OTHER"]
    memo: Memo | None = None
    requestedAssigneeRef: (
        Annotated[str, StringConstraints(min_length=1, max_length=64)] | None
    ) = None
    requestId: UUID


@router.post("/{case_ref}/assignment-request")
async def send_request(
    case_ref: str,
    body: RequestIn,
    db: DB,
    person: Clinician = Depends(require_clinician),
) -> JSONResponse:
    person = await account_access.effective(db, person)
    case = await owned_case(db, person, case_ref)
    tenant = person.tenant_id
    request_id = str(body.requestId)
    again = await db.scalar(
        select(AssignmentRequest).where(
            AssignmentRequest.requester_ref == person.reference,
            AssignmentRequest.request_id == request_id,
        )
    )
    now = datetime.now(UTC)
    if again is not None:
        if again.case_id != case.id:
            raise AppException(
                "REQUEST_ID_REUSED", "다른 요청에 사용한 요청번호입니다.", 409
            )
        await db.commit()
        return JSONResponse(view(again, now), headers=NO_STORE)
    current = await latest(db, person, case)
    if current is not None and current.state == rules.OPEN:
        raise AppException(
            "ASSIGNMENT_REQUEST_OPEN", "이미 담당 변경을 요청한 접수입니다.", 409
        )
    everyone = await rules.people(db, tenant)
    wanted = body.requestedAssigneeRef
    if wanted is None and rules.requested_required(case, tenant, everyone):
        raise AppException(
            "REQUESTED_ASSIGNEE_REQUIRED",
            "넘겨받을 의료진을 골라 주세요.",
            422,
            {"field": "requestedAssigneeRef"},
        )
    if wanted is not None and (
        wanted == person.subject_id or wanted not in await rules.clinicians(db, tenant)
    ):
        raise AppException(
            "REQUESTED_ASSIGNEE_INVALID",
            "같은 병원의 사용 중인 다른 의료진을 골라 주세요.",
            422,
            {"field": "requestedAssigneeRef"},
        )
    row = AssignmentRequest(
        id=str(uuid4()),
        tenant=tenant,
        case_id=case.id,
        requester_ref=person.reference,
        reason=body.reason,
        memo=body.memo or None,
        requested_ref=f"person:{tenant}:{wanted}" if wanted else None,
        state=rules.OPEN,
        request_id=request_id,
        created_at=now,
    )
    db.add(row)
    audit_log.record(
        db,
        audit_log.CREATE,
        case.public_id,
        entity="AssignmentRequest",
        actor=person.reference,
        detail={
            "event": "ASSIGNEE_CHANGE_REQUESTED",
            "reason": body.reason,
            "requested": row.requested_ref,
            "requestId": request_id,
        },
    )
    saved = view(row, now)
    await db.commit()
    return JSONResponse(saved, status_code=201, headers=NO_STORE)
