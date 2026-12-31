"""운영콘솔 외부 지원 건별 임시 계정 API (ADM 08.06a)

API-ADM-VENDOR-01(가칭) 발급 요청, API-ADM-VENDOR-02(가칭) 회수.
실제 경로는 docs/api-map.md.
운영자와 시스템관리자가 요청하고, 요청에서 지정한 보안담당자가 승인 · 거절 · 회수한다.
자기 요청은 자기가 승인하지 못하고, 외부 지원 인력이 스스로 발급받는 경로는 없다.
승인할 때 계정 정보(아이디, 임시 비밀번호)를 한 번만 돌려주고
비밀번호 원문은 남기지 않는다.
"""

from datetime import timedelta
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.config import settings
from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import VendorAccount
from app.models.local_account import LocalAccount
from app.routers.console_accounts import DB, reply
from app.services import audit_log, clock
from app.services.console import incidents, notices, roles, vendor
from app.services.console import sessions as console_sessions
from app.services.mediup import local_credentials as local

router = APIRouter(prefix="/api/v1/console/vendor-accounts", include_in_schema=False)
Viewer = Annotated[
    ConsoleActor,
    Depends(require_roles(roles.OPERATOR, roles.SYSTEM, roles.SECURITY)),
]
PAGE = 50
REQUESTERS = frozenset({roles.OPERATOR, roles.SYSTEM})

Menu = Literal["HEALTH", "BACKUP", "INSTALL", "INCIDENTS", "BUNDLES"]
SELF_APPROVAL = (
    "본인이 요청한 계정은 승인할 수 없습니다. 다른 보안담당자에게 승인을 요청해 주세요."
)


class RequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requestId: UUID
    ticketRef: str = Field(min_length=1, max_length=32)
    affiliation: str = Field(min_length=1, max_length=40)
    purpose: str = Field(min_length=1, max_length=60)
    allowedMenus: list[Menu] = Field(min_length=1, max_length=5)
    startsAt: str = Field(min_length=1, max_length=40)
    expiresAt: str = Field(min_length=1, max_length=40)
    approverRef: str = Field(min_length=1, max_length=64)


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=1)
    reason: str = Field(default="", max_length=200)


class RevokeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    version: int = Field(ge=1)


def missing() -> AppException:
    return AppException(
        "VENDOR_ACCOUNT_NOT_FOUND", "임시 계정 요청을 찾을 수 없습니다.", 404
    )


def changed() -> AppException:
    return AppException(
        "VENDOR_STATE",
        "이미 처리한 요청입니다. 최신 상태를 확인해 주세요.",
        409,
    )


def security_only(actor: ConsoleActor) -> None:
    if roles.SECURITY not in actor.roles:
        raise AppException(
            "VENDOR_APPROVE_FORBIDDEN",
            "임시 계정을 승인하거나 회수할 권한이 없습니다.",
            403,
        )


def can(actor: ConsoleActor) -> dict[str, bool]:
    return {
        "request": bool(actor.roles & REQUESTERS),
        "approve": roles.SECURITY in actor.roles,
    }


async def officers(db: DB, tenant: str) -> list[LocalAccount]:
    rows = await db.scalars(
        select(LocalAccount).where(
            LocalAccount.tenant == tenant, LocalAccount.state == "active"
        )
    )
    return [r for r in rows if roles.SECURITY in (r.ops_roles or [])]


def record(
    db: DB, actor: ConsoleActor, acc: VendorAccount, event: str, action: str, **d: Any
) -> None:
    vendor.record(
        db,
        actor.tenant,
        acc,
        event,
        action,
        actor=actor.login,
        principal_ref=actor.ref,
        **d,
    )


async def names(db: DB, tenant: str) -> dict[str, str]:
    rows = await db.scalars(select(LocalAccount).where(LocalAccount.tenant == tenant))
    return {r.subject: r.display for r in rows}


@router.get("")
async def list_accounts(actor: Viewer, db: DB) -> JSONResponse:
    """요청과 발급 이력(⑩), 승인할 보안담당자 목록, 허용 메뉴, 유효 시간 한도"""
    now = clock.now()
    if await vendor.expire_due(db, actor.tenant, now):
        await db.commit()
    known = await names(db, actor.tenant)
    rows = list(
        await db.scalars(
            select(VendorAccount)
            .where(VendorAccount.tenant == actor.tenant)
            .order_by(VendorAccount.seq.desc())
            .limit(PAGE)
        )
    )
    items = [vendor.view(r, now, known) for r in rows]
    return reply(
        {
            "items": items,
            "inUse": sum(1 for i in items if i["state"] == vendor.IN_USE),
            "waiting": sum(1 for i in items if i["state"] == vendor.REQUESTED),
            "approvers": [
                {"subject": r.subject, "name": r.display, "dept": r.department}
                for r in await officers(db, actor.tenant)
                if r.subject != actor.subject
            ],
            "menus": list(vendor.MENUS),
            "maxHours": settings.mediup_vendor_max_hours,
            "serverTime": notices.stamp(now),
            "can": can(actor),
        }
    )


@router.post("")
async def request_account(body: RequestIn, actor: Viewer, db: DB) -> JSONResponse:
    """⑨ [임시 계정 요청] → 승인 대기. 무기한 · 범위 초과는 거부"""
    if not actor.roles & REQUESTERS:
        raise AppException(
            "VENDOR_REQUEST_FORBIDDEN", "임시 계정을 요청할 권한이 없습니다.", 403
        )
    now = clock.now()
    again: VendorAccount | None = await db.scalar(
        select(VendorAccount).where(
            VendorAccount.tenant == actor.tenant,
            VendorAccount.request_id == str(body.requestId),
        )
    )
    if again is not None:
        return reply(vendor.view(again, now, await names(db, actor.tenant)))
    try:
        start, end = notices.parse(body.startsAt), notices.parse(body.expiresAt)
    except ValueError:
        start = end = None
    limit = settings.mediup_vendor_max_hours
    if (
        start is None
        or end is None
        or end <= start
        or end <= now
        # 날짜가 아니라 시간으로 잰다. 야간 운영 작업(07.07)이 자정에 끊기지 않게(Q-243)
        or end - start > timedelta(hours=limit)
    ):
        raise AppException(
            "VENDOR_WINDOW_INVALID",
            f"유효 시간은 시작보다 늦게, {limit}시간 이하로 정해 주세요. "
            "무기한 계정은 만들 수 없습니다.",
            422,
            details={"maxHours": limit},
        )
    approver = next(
        (r for r in await officers(db, actor.tenant) if r.subject == body.approverRef),
        None,
    )
    if approver is None or approver.subject == actor.subject:
        raise AppException(
            "VENDOR_APPROVER_INVALID",
            "승인할 보안담당자를 골라 주세요. 요청한 본인은 승인자가 될 수 없습니다.",
            422,
            details={"field": "approverRef"},
        )
    if incidents.long_number(body.purpose, body.ticketRef, body.affiliation):
        raise AppException(
            "VENDOR_TEXT_SUSPECT",
            "지원 내용에 환자 정보가 포함된 것 같습니다. "
            "문서 접수번호로 바꿔 적어 주세요.",
            422,
        )
    seq = (
        await db.scalar(
            select(func.max(VendorAccount.seq)).where(
                VendorAccount.tenant == actor.tenant
            )
        )
        or 0
    ) + 1
    menus = [m for m in vendor.MENUS if m in body.allowedMenus]
    acc = VendorAccount(
        id=str(uuid4()),
        tenant=actor.tenant,
        seq=seq,
        request_id=str(body.requestId),
        ticket_ref=body.ticketRef,
        affiliation=body.affiliation,
        purpose=body.purpose,
        allowed_menus=menus,
        starts_at=start,
        expires_at=end,
        approver_subject=approver.subject,
        requested_by=actor.ref,
        requested_name=actor.name,
        state=vendor.REQUESTED,
        version=1,
        created_at=now,
        updated_at=now,
    )
    db.add(acc)
    record(
        db,
        actor,
        acc,
        "EVT-VENDOR-ACCOUNT-REQUESTED",
        audit_log.CREATE,
        startsAt=notices.stamp(start),
        expiresAt=notices.stamp(end),
        approver=approver.subject,
    )
    await db.commit()
    return reply(vendor.view(acc, now, await names(db, actor.tenant)), 201)


async def pending(db: DB, actor: ConsoleActor, ref: str, version: int) -> VendorAccount:
    security_only(actor)
    acc = await vendor.find(db, actor.tenant, ref)
    if acc is None:
        raise missing()
    if acc.requested_by == actor.ref:
        raise AppException("VENDOR_SELF_APPROVAL", SELF_APPROVAL, 409)
    if acc.state != vendor.REQUESTED or acc.version != version:
        raise changed()
    if acc.approver_subject != actor.subject:
        raise AppException(
            "VENDOR_APPROVER_MISMATCH",
            "요청에서 지정한 보안담당자만 승인할 수 있습니다.",
            409,
        )
    return acc


@router.post("/{ref}/approve")
async def approve(ref: str, body: DecideIn, actor: Viewer, db: DB) -> JSONResponse:
    """승인 → 계정 정보 1회 표시. 아이디 ext-…, 임시 비밀번호는 다시 볼 수 없다"""
    acc = await pending(db, actor, ref, body.version)
    now = clock.now()
    if (vendor.aware(acc.expires_at) or now) <= now:
        raise AppException(
            "VENDOR_WINDOW_PASSED",
            "유효 시간이 이미 지났습니다. 새로 요청해 주세요.",
            409,
        )
    secret = vendor.password()
    acc.login = vendor.login_of(acc.seq)
    acc.password_hash = await local.hash_secret(secret)
    acc.state = vendor.ACTIVE
    acc.decided_by = actor.ref
    acc.decided_name = actor.name
    acc.decided_at = now
    acc.version += 1
    acc.updated_at = now
    record(
        db,
        actor,
        acc,
        "EVT-VENDOR-ACCOUNT-CREATED",
        audit_log.CREATE,
        loginId=acc.login,
        startsAt=notices.stamp(acc.starts_at),
        expiresAt=notices.stamp(acc.expires_at),
    )
    await db.commit()
    data = vendor.view(acc, now, await names(db, actor.tenant))
    data["credentials"] = {"loginId": acc.login, "password": secret}
    response = reply(data)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/{ref}/reject")
async def reject(ref: str, body: DecideIn, actor: Viewer, db: DB) -> JSONResponse:
    acc = await pending(db, actor, ref, body.version)
    if not body.reason:
        raise AppException(
            "VENDOR_REASON_REQUIRED",
            "거절 사유를 적어 주세요.",
            422,
            details={"field": "reason"},
        )
    now = clock.now()
    acc.state = vendor.REJECTED
    acc.reject_reason = body.reason
    acc.decided_by = actor.ref
    acc.decided_name = actor.name
    acc.decided_at = now
    acc.version += 1
    acc.updated_at = now
    record(db, actor, acc, "EVT-VENDOR-ACCOUNT-REJECTED", audit_log.UPDATE)
    await db.commit()
    return reply(vendor.view(acc, now, await names(db, actor.tenant)))


@router.post("/{ref}/revoke")
async def revoke(ref: str, body: RevokeIn, actor: Viewer, db: DB) -> JSONResponse:
    """API-ADM-VENDOR-02 회수: 계정을 멈추고 사용 중 세션을 끝낸다"""
    security_only(actor)
    acc = await vendor.find(db, actor.tenant, ref)
    if acc is None:
        raise missing()
    now = clock.now()
    if acc.state != vendor.ACTIVE or acc.version != body.version:
        raise changed()
    if vendor.shown(acc, now) == vendor.EXPIRED:
        await vendor.expire_due(db, actor.tenant, now)
        await db.commit()
        raise changed()
    acc.state = vendor.REVOKED
    acc.revoked_by = actor.ref
    acc.revoked_name = actor.name
    acc.ended_at = now
    acc.version += 1
    acc.updated_at = now
    ended = await console_sessions.end_for(db, actor.tenant, vendor.subject_of(acc))
    record(
        db,
        actor,
        acc,
        "EVT-VENDOR-ACCOUNT-REVOKED",
        audit_log.UPDATE,
        requestId=str(body.requestId),
        sessionsEnded=ended,
    )
    await db.commit()
    return reply(vendor.view(acc, now, await names(db, actor.tenant)))
