"""승인 요청: 2인 승인을 켠 병원의 정책 적용 · 완전 삭제 · 복구 (ADM 02.04, 12-21 PO)

실행하려는 사람이 요청하면 다른 정책관리자가 대상 화면(03.05a · 03.08a · 07.02)에서
승인하거나 반려한다. 24시간이 지나면 만료, 요청 뒤 대상이 바뀌면 무효다. 표에는 대상의
종류와 번호, 버전만 둔다(환자 정보와 문서 내용 없음). 영구 기록은 감사 기록이 맡는다.

승인은 `claim` 의 조건부 UPDATE 로 한 번만 된다. 두 사람이 함께 눌러도 뒤에 온 쪽은
0행이 바뀌어 409 다. 만료와 무효는 읽을 때마다 판정하고, 상태로 적는
일은 `sweep` 이 한다.
"""

import hashlib
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.console import ConsoleActor
from app.exceptions import AppException
from app.models.console import ApprovalRequest, DeletionTrack
from app.services import audit_log, clock
from app.services.clock import aware, iso
from app.services.console import backups, deletions, policy, two_person
from app.services.console import retention as ret

POLICY, PURGE, RESTORE = "POLICY", "PURGE", "RESTORE"
KINDS = (POLICY, PURGE, RESTORE)
PENDING, APPROVED, REJECTED, CANCELLED, EXPIRED, INVALID = (
    "PENDING",
    "APPROVED",
    "REJECTED",
    "CANCELLED",
    "EXPIRED",
    "INVALID",
)
# 요청한 사람에게 결과로 알리는 상태. 본인이 거둔 것과 승인된 것은 화면에 바로 보인다
RETURNED = (REJECTED, EXPIRED, INVALID)
LIFETIME = timedelta(hours=24)
RUNNABLE = (ret.READY, ret.PARTIAL_FAILED)
ENTITY = "ApprovalRequest"
EVENT = "EVT-APPROVAL"
SYSTEM_ACTOR = ("system", "system:approval")


# ---------------------------------------------------------------- 오류


def already_pending() -> AppException:
    return AppException(
        "APPROVAL_PENDING", "이미 승인을 기다리는 요청이 있습니다.", 409
    )


def closed(state: str) -> AppException:
    text = {
        EXPIRED: "승인 요청이 24시간이 지나 만료되었습니다.",
        INVALID: "요청한 뒤 대상이 바뀌어 승인 요청이 무효가 되었습니다.",
    }.get(state, "이미 처리된 승인 요청입니다.")
    return AppException("APPROVAL_CLOSED", text, 409, {"state": state})


def required() -> AppException:
    return AppException(
        "APPROVAL_REQUIRED", "다른 정책관리자의 승인이 필요합니다.", 409
    )


# ---------------------------------------------------------------- 대상의 지금 버전


def fingerprint(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


async def target_version(
    db: AsyncSession, tenant: str, kind: str, ref: str
) -> str | None:
    """요청할 때와 승인할 때 견주는 값. 실행할 수 없는 대상이면 None"""
    if kind == POLICY:
        state = await policy.state(db, tenant)
        found = await policy.changes(db, tenant)
        if not found or ref != policy.draft_label(state.draft_seq):
            return None
        return policy.diff_hash(found, state.active_version, state.draft_seq)
    if kind == PURGE:
        track = await db.scalar(
            select(DeletionTrack)
            .where(
                DeletionTrack.tenant == tenant,
                DeletionTrack.seq == deletions.parse_label(ref),
            )
            .execution_options(populate_existing=True)
        )
        if track is None or track.state not in RUNNABLE:
            return None
        return f"{track.state}:{track.version}"
    run = await backups.by_ref(db, tenant, ref)
    if run is None or not backups.restorable(run):
        return None
    return fingerprint(run.id, run.result, iso(run.finished_at), run.key_ref)


# ---------------------------------------------------------------- 조회


async def by_id(db: AsyncSession, tenant: str, ref: str) -> ApprovalRequest:
    row: ApprovalRequest | None = await db.scalar(
        select(ApprovalRequest)
        .where(ApprovalRequest.tenant == tenant, ApprovalRequest.id == ref)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise AppException("NOT_FOUND", "승인 요청을 찾을 수 없습니다.", 404)
    return row


async def by_request(
    db: AsyncSession, tenant: str, request_id: str
) -> ApprovalRequest | None:
    row: ApprovalRequest | None = await db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.tenant == tenant, ApprovalRequest.request_id == request_id
        )
    )
    return row


async def _pending(
    db: AsyncSession, tenant: str, kind: str | None = None, ref: str | None = None
) -> list[ApprovalRequest]:
    query = select(ApprovalRequest).where(
        ApprovalRequest.tenant == tenant, ApprovalRequest.state == PENDING
    )
    if kind is not None:
        query = query.where(ApprovalRequest.kind == kind)
    if ref is not None:
        query = query.where(ApprovalRequest.target_ref == ref)
    rows = await db.scalars(query.order_by(ApprovalRequest.requested_at))
    return list(rows)


async def verdict(db: AsyncSession, row: ApprovalRequest) -> str:
    """지금 상태. 기다리던 요청이 만료됐거나 대상이 바뀌었으면 그 상태를 돌려준다"""
    if row.state != PENDING:
        return row.state
    if aware(row.expires_at) <= clock.now():
        return EXPIRED
    if not await two_person.required(db, row.tenant):
        return INVALID
    now = await target_version(db, row.tenant, row.kind, row.target_ref)
    return PENDING if now == row.target_version else INVALID


async def waiting(
    db: AsyncSession, tenant: str, kind: str | None = None, ref: str | None = None
) -> list[ApprovalRequest]:
    """지금 승인할 수 있는 요청만(만료와 무효는 뺀다). 오래된 것부터"""
    return [
        r
        for r in await _pending(db, tenant, kind, ref)
        if await verdict(db, r) == PENDING
    ]


async def open_for(
    db: AsyncSession, tenant: str, kind: str, ref: str
) -> ApprovalRequest | None:
    found = await waiting(db, tenant, kind, ref)
    return found[0] if found else None


async def returned(
    db: AsyncSession, actor: ConsoleActor, kind: str, ref: str | None = None
) -> dict[str, Any] | None:
    """내가 보낸 마지막 요청이 반려 · 만료 · 무효로 끝났으면 그 결과"""
    query = select(ApprovalRequest).where(
        ApprovalRequest.tenant == actor.tenant, ApprovalRequest.kind == kind
    )
    if ref is not None:
        query = query.where(ApprovalRequest.target_ref == ref)
    row = await db.scalar(query.order_by(ApprovalRequest.requested_at.desc()).limit(1))
    if row is None or row.requested_by != actor.ref:
        return None
    state = await verdict(db, row)
    if state not in RETURNED:
        return None
    return {
        "state": state,
        "at": iso(row.decided_at),
        "name": row.decided_name,
        "reason": row.reject_reason,
    }


async def usable_restore(
    db: AsyncSession, tenant: str, ref: str, requester: str | None = None
) -> ApprovalRequest | None:
    """승인받고 아직 실행하지 않은 복구. 24시간 동안, 복구 지점이 그대로일 때만"""
    query = select(ApprovalRequest).where(
        ApprovalRequest.tenant == tenant,
        ApprovalRequest.kind == RESTORE,
        ApprovalRequest.target_ref == ref,
        ApprovalRequest.state == APPROVED,
        ApprovalRequest.result_ref.is_(None),
    )
    if requester is not None:
        query = query.where(ApprovalRequest.requested_by == requester)
    row: ApprovalRequest | None = await db.scalar(
        query.order_by(ApprovalRequest.requested_at.desc()).limit(1)
    )
    if row is None or row.decided_at is None:
        return None
    if aware(row.decided_at) + LIFETIME <= clock.now():
        return None
    now = await target_version(db, tenant, RESTORE, ref)
    return row if now == row.target_version else None


def view(row: ApprovalRequest, actor: ConsoleActor) -> dict[str, Any]:
    mine = row.requested_by == actor.ref
    return {
        "id": row.id,
        "kind": row.kind,
        "state": row.state,
        "name": row.requested_name,
        "at": iso(row.requested_at),
        "expiresAt": iso(row.expires_at),
        "reason": row.reason,
        "approvalRef": row.approval_ref,
        "mine": mine,
        "decidedName": row.decided_name,
        "decidedAt": iso(row.decided_at),
    }


# ---------------------------------------------------------------- 바꾸기


def audit(
    db: AsyncSession,
    actor: tuple[str, str],
    row: ApprovalRequest,
    stage: str,
    **detail: Any,
) -> None:
    login, ref = actor
    audit_log.record(
        db,
        audit_log.UPDATE,
        row.id,
        actor=login,
        entity=ENTITY,
        detail={
            "event": EVENT,
            "stage": stage,
            "tenant": row.tenant,
            "kind": row.kind,
            "targetRef": row.target_ref,
            "requestedBy": row.requested_by,
            **detail,
        },
        principal_ref=ref,
    )


async def request(
    db: AsyncSession,
    actor: ConsoleActor,
    kind: str,
    ref: str,
    *,
    reason: str,
    request_id: str,
    approval_ref: str | None = None,
) -> ApprovalRequest:
    """승인 요청을 남긴다. 커밋까지 한다(부분 유일 색인의 충돌을 409 로 바꾸려고)"""
    await sweep(db, actor.tenant, kind, ref)
    if await _pending(db, actor.tenant, kind, ref):
        raise already_pending()
    version = await target_version(db, actor.tenant, kind, ref)
    if version is None:
        raise closed(INVALID)
    now = clock.now()
    row = ApprovalRequest(
        id=str(uuid4()),
        tenant=actor.tenant,
        kind=kind,
        target_ref=ref,
        target_version=version,
        state=PENDING,
        requested_by=actor.ref,
        requested_name=actor.name,
        reason=reason,
        approval_ref=approval_ref,
        request_id=request_id,
        requested_at=now,
        expires_at=now + LIFETIME,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise already_pending() from exc
    audit(
        db,
        (actor.login, actor.ref),
        row,
        "REQUESTED",
        reason=reason,
        approvalRef=approval_ref,
        expiresAt=iso(row.expires_at),
        requestId=request_id,
    )
    await db.commit()
    return row


async def claim(
    db: AsyncSession,
    row: ApprovalRequest,
    state: str,
    actor: ConsoleActor,
    request_id: str,
    reason: str | None = None,
) -> None:
    """기다리는 요청을 한 사람만 처리한다. 커밋은 부르는 쪽"""
    now = clock.now()
    if not await _move(
        db,
        row,
        state,
        decided_by=actor.ref,
        decided_name=actor.name,
        decided_at=now,
        decide_request=request_id,
        reject_reason=reason,
    ):
        ref, tenant = row.id, row.tenant
        await db.rollback()
        raise closed((await by_id(db, tenant, ref)).state)
    audit(
        db,
        (actor.login, actor.ref),
        row,
        state,
        reason=reason,
        requestId=request_id,
    )


async def _move(
    db: AsyncSession, row: ApprovalRequest, state: str, **values: Any
) -> bool:
    done: CursorResult[Any] = await db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == row.id, ApprovalRequest.state == PENDING)
        .values(state=state, **values)
        .execution_options(synchronize_session=False)
    )
    if done.rowcount != 1:
        return False
    await db.refresh(row)
    return True


async def use(db: AsyncSession, row: ApprovalRequest, result_ref: str) -> None:
    """승인받은 복구를 한 번만 쓴다. 커밋은 부르는 쪽"""
    done: CursorResult[Any] = await db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == row.id, ApprovalRequest.result_ref.is_(None))
        .values(result_ref=result_ref)
        .execution_options(synchronize_session=False)
    )
    if done.rowcount != 1:
        await db.rollback()
        raise required()


async def sweep(
    db: AsyncSession, tenant: str, kind: str | None = None, ref: str | None = None
) -> int:
    """만료와 무효를 상태로 적고 감사 기록을 남긴다. 커밋은 부르는 쪽"""
    moved = 0
    for row in await _pending(db, tenant, kind, ref):
        state = await verdict(db, row)
        if state != PENDING and await _move(db, row, state, decided_at=clock.now()):
            audit(db, SYSTEM_ACTOR, row, state)
            moved += 1
    return moved
