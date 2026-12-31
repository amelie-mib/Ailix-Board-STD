"""운영콘솔 승인 요청 API (ADM 02.04, 12-21 PO)

요청은 실행하는 화면의 API 가 남긴다(03.05a `/settings/apply`, 03.08a
`/deletions/{ref}/run` · `/retry`, 07.02 `/restore/approval`). 여기서는 다른
정책관리자가 승인하거나 반려하고, 요청한 사람이 거둔다.

정책 적용과 완전 삭제는 승인하는 요청이 바로 실행한다. 복구는 07.02 '승인' 항목만
충족하고 실행은 요청한 사람이 한다.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import ApprovalRequest
from app.routers.common import forbidden, reply
from app.routers.console_accounts import DB
from app.routers.console_policy import Reason, run_apply, versions, who
from app.routers.console_retention import require_run, run_track, track_of
from app.services import clock
from app.services.console import (
    approval_requests,
    deletions,
    policy,
    roles,
    two_person,
)

router = APIRouter(prefix="/api/v1/console/approvals", include_in_schema=False)
Approver = Annotated[ConsoleActor, Depends(require_roles(roles.POLICY))]
# 요청하는 사람: 정책 적용과 완전 삭제는 정책관리자, 복구는 시스템관리자
Requester = Annotated[ConsoleActor, Depends(require_roles(roles.POLICY, roles.SYSTEM))]
# 승인하는 사이 대상이 바뀌었다는 오류
MOVED = frozenset({"POLICY_VERSION_CONFLICT", "VALIDATION_STALE"})


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    # 승인하는 사람의 비밀번호 다시 확인. 남기지 않는다
    password: SecretStr = Field(min_length=1, max_length=128)
    requestId: UUID


class RejectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Reason
    requestId: UUID


class CancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID


def shown(
    row: ApprovalRequest, actor: ConsoleActor, job: str | None = None
) -> Response:
    return reply({"approval": approval_requests.view(row, actor), "jobId": job})


async def still_open(db: DB, row: ApprovalRequest) -> None:
    """만료됐거나 대상이 바뀐 요청이면 그 상태로 적고 409"""
    if row.state != approval_requests.PENDING:
        raise approval_requests.closed(row.state)
    await approval_requests.sweep(db, row.tenant, row.kind, row.target_ref)
    await db.commit()
    if row.state != approval_requests.PENDING:
        raise approval_requests.closed(row.state)


async def for_approver(
    db: DB, actor: ConsoleActor, ref: str, request_id: str
) -> tuple[ApprovalRequest, bool]:
    """승인 · 반려할 요청과, 응답을 잃은 같은 처리인지. 요청한 본인은 막는다"""
    row = await approval_requests.by_id(db, actor.tenant, ref)
    if row.requested_by == actor.ref:
        raise two_person.same_approver()
    if row.kind == approval_requests.PURGE:
        await require_run(db, actor)
    if row.decide_request == request_id and row.decided_by == actor.ref:
        return row, True
    if row.kind == approval_requests.PURGE:
        # 대상의 지금 상태로 다시 판정한 뒤 버전을 견준다
        track = await track_of(db, actor.tenant, row.target_ref)
        current = await deletions.current_policy(db, actor.tenant)
        await deletions.refresh(db, track, current, clock.now(), who(actor))
        await db.flush()
    await still_open(db, row)
    return row, False


@router.post("/{ref}/approve")
async def approve(ref: str, body: ApproveIn, actor: Approver, db: DB) -> Response:
    """[승인]. 승인과 실행은 한 번만 된다(`claim` 이 상태를 조건으로 바꾼다)"""
    request_id = str(body.requestId)
    row, again = await for_approver(db, actor, ref, request_id)
    if again:
        return shown(row, actor, row.result_ref)
    await two_person.check_password(
        db, actor, body.password.get_secret_value(), "APPROVAL"
    )
    if row.kind == approval_requests.POLICY:
        return await approve_policy(db, actor, row, request_id)
    if row.kind == approval_requests.PURGE:
        return await approve_purge(db, actor, row, request_id)
    await approval_requests.claim(
        db, row, approval_requests.APPROVED, actor, request_id
    )
    await db.commit()
    return shown(row, actor)


async def approve_policy(
    db: DB, actor: ConsoleActor, row: ApprovalRequest, request_id: str
) -> Response:
    """승인과 적용이 한 트랜잭션이다. 적용하지 못하면 승인도 되돌아가 대기로 남는다"""
    ref, tenant = row.id, row.tenant
    latest = await policy.latest_validation(db, tenant)
    state = await versions(db, tenant)
    if latest is None:
        raise policy.stale_validation()
    request = policy.ApplyRequest(
        validation_id=latest.id,
        diff_hash=row.target_version,
        expected_version=state.active_version,
        reason=row.reason,
        approval_ref=row.approval_ref,
        request_id=request_id,
        approval_requested_by=row.requested_by,
    )
    await approval_requests.claim(
        db, row, approval_requests.APPROVED, actor, request_id
    )
    try:
        job = await run_apply(db, actor, request)
    except AppException as exc:
        await db.rollback()
        if exc.code in MOVED:
            await still_open(db, await approval_requests.by_id(db, tenant, ref))
        raise
    row = await approval_requests.by_id(db, tenant, ref)
    row.result_ref = job["jobId"]
    await db.commit()
    return shown(row, actor, row.result_ref)


async def approve_purge(
    db: DB, actor: ConsoleActor, row: ApprovalRequest, request_id: str
) -> Response:
    """승인을 먼저 맡고(다른 승인은 409) 지운다. 결과는 03.08a 의 상태로 본다"""
    ref, tenant = row.id, row.tenant
    consent = deletions.Consent(
        row.reason, two_person=True, requested_by=row.requested_by
    )
    await approval_requests.claim(
        db, row, approval_requests.APPROVED, actor, request_id
    )
    now = await approval_requests.target_version(db, tenant, row.kind, row.target_ref)
    if now != row.target_version:
        # 비밀번호를 확인하는 사이 대상이 바뀌었다
        await db.rollback()
        await still_open(db, await approval_requests.by_id(db, tenant, ref))
        raise approval_requests.closed(approval_requests.INVALID)
    track = await track_of(db, tenant, row.target_ref)
    await run_track(db, actor, track, request_id, consent)
    return shown(await approval_requests.by_id(db, tenant, ref), actor)


@router.post("/{ref}/reject")
async def reject(ref: str, body: RejectIn, actor: Approver, db: DB) -> Response:
    """[반려]. 사유는 요청한 사람에게 보인다"""
    row, again = await for_approver(db, actor, ref, str(body.requestId))
    if not again:
        await approval_requests.claim(
            db,
            row,
            approval_requests.REJECTED,
            actor,
            str(body.requestId),
            body.reason,
        )
        await db.commit()
    return shown(row, actor)


@router.post("/{ref}/cancel")
async def cancel(ref: str, body: CancelIn, actor: Requester, db: DB) -> Response:
    """[요청 취소]. 요청한 사람이 승인 전까지만 거둔다"""
    row = await approval_requests.by_id(db, actor.tenant, ref)
    if row.requested_by != actor.ref:
        raise forbidden("APPROVAL_NOT_MINE", "요청한 사람만 취소할 수 있습니다.")
    if row.decide_request != str(body.requestId):
        await still_open(db, row)
        await approval_requests.claim(
            db, row, approval_requests.CANCELLED, actor, str(body.requestId)
        )
        await db.commit()
    return shown(row, actor)
