"""운영콘솔 장애 분석 자료 검토와 반출 API (ADM 08.02)

API-ADM-SUPPORT-01(가칭). 실제 경로는 docs/api-map.md.
시스템관리자가 병원 담당자 확인과 병원 승인 번호를 갖춰 자료를 만들고(없으면 422),
생성 뒤 민감정보 검사에 걸리면 자료를 버린다. 반출은 보안담당자가 승인하거나 거절하고,
승인 전에는 내려받지 못한다(TEST-ADM-SUP-01). 승인 번호는 06.02 와 같은 형식
규칙이고, 내려받는 파일은 06.02 와 같은 AES-256 암호 ZIP 이다
(Q-238, app/services/console/sealed.py).
감사 EVT-SUPPORT-BUNDLE-CREATE · EVT-SUPPORT-BUNDLE-EXPORT 에는 범위, 승인 번호,
결정만 남긴다(자료 내용과 사유 문장 없음).
"""

from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import SupportBundle
from app.routers.console_accounts import DB, reply
from app.services import audit_log, clock
from app.services.console import incidents as incident_store
from app.services.console import roles, sealed
from app.services.console import support_bundles as store

router = APIRouter(prefix="/api/v1/console/support-bundles", include_in_schema=False)
# 외부 지원 임시 계정(08.06a)은 '장애 분석 자료'를 허용받았으면 목록만(내려받기 없음)
Viewer = Annotated[
    ConsoleActor,
    Depends(require_roles(roles.SYSTEM, roles.SECURITY, vendor_menu="BUNDLES")),
]
ENTITY = "SupportBundle"
PAGE = 50

Include = Literal["VERSIONS", "ERRORS"]
DISCARDED = (
    "생성한 자료에서 환자 정보로 보이는 항목이 발견되어 폐기했습니다. "
    "범위를 줄여 다시 생성해 주세요."
)


class CreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requestId: UUID
    incidentRef: str = Field(min_length=1, max_length=16)
    include: list[Include] = Field(min_length=1, max_length=2)
    # ⑧ 병원 승인 번호, ⑦ 병원 담당자 확인
    approvalRef: str = Field(default="", max_length=64)
    reviewed: bool = False


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["APPROVE", "REJECT"]
    reason: str = Field(default="", max_length=200)


def missing() -> AppException:
    return AppException("BUNDLE_NOT_FOUND", "장애 분석 자료를 찾을 수 없습니다.", 404)


def no_incident() -> AppException:
    return AppException("INCIDENT_NOT_FOUND", "장애 기록을 찾을 수 없습니다.", 404)


def can(actor: ConsoleActor) -> dict[str, bool]:
    return {
        "create": roles.SYSTEM in actor.roles,
        "approve": roles.SECURITY in actor.roles,
    }


def record(
    db: DB,
    actor: ConsoleActor,
    bundle: SupportBundle,
    event: str,
    action: str,
    **detail: object,
) -> None:
    audit_log.record(
        db,
        action,
        bundle.id,
        actor=actor.login,
        entity=ENTITY,
        detail={
            "event": event,
            "tenant": actor.tenant,
            "bundleId": store.label(bundle.seq),
            "incidentRef": bundle.incident_ref,
            "include": list(bundle.include),
            "approvalRef": bundle.approval_ref,
            **detail,
        },
        principal_ref=actor.ref,
    )


@router.get("")
async def list_bundles(
    actor: Viewer,
    db: DB,
    incident: Annotated[str | None, Query(max_length=16)] = None,
) -> JSONResponse:
    """대상 장애와 그 장애의 자료 목록. 장애를 고르지 않으면 최근 자료"""
    target: dict[str, Any] | None = None
    where = [SupportBundle.tenant == actor.tenant]
    if incident:
        found = await incident_store.find(db, actor.tenant, incident)
        if found is None:
            raise no_incident()
        target = {
            "ref": incident_store.label(found.seq),
            "title": found.title,
            "state": found.state,
        }
        where.append(SupportBundle.incident_ref == target["ref"])
    rows = await db.scalars(
        select(SupportBundle)
        .where(*where)
        .order_by(SupportBundle.seq.desc())
        .limit(PAGE)
    )
    waiting = await db.scalar(
        select(func.count())
        .select_from(SupportBundle)
        .where(
            SupportBundle.tenant == actor.tenant,
            SupportBundle.state == store.AWAITING,
        )
    )
    return reply(
        {
            "incident": target,
            "items": [store.view(r) for r in rows],
            "includes": list(store.INCLUDES),
            "awaitingCount": int(waiting or 0),
            "can": can(actor),
        }
    )


@router.post("")
async def create(body: CreateIn, actor: Viewer, db: DB) -> JSONResponse:
    """⑨ [자료 생성 요청]: 확인과 승인 번호를 본 뒤 만들고, 만든 뒤 검사한다"""
    if roles.SYSTEM not in actor.roles:
        raise AppException(
            "BUNDLE_FORBIDDEN", "장애 분석 자료를 만들 권한이 없습니다.", 403
        )
    again: SupportBundle | None = await db.scalar(
        select(SupportBundle).where(
            SupportBundle.tenant == actor.tenant,
            SupportBundle.request_id == str(body.requestId),
        )
    )
    if again is not None:
        return reply(store.view(again))
    if not body.reviewed or not body.approvalRef:
        raise AppException(
            "BUNDLE_APPROVAL_REQUIRED",
            "병원 담당자 확인과 병원 승인 번호가 있어야 자료를 만들 수 있습니다.",
            422,
            details={
                "fields": [
                    name
                    for name, ok in (
                        ("reviewed", body.reviewed),
                        ("approvalRef", bool(body.approvalRef)),
                    )
                    if not ok
                ]
            },
        )
    if not sealed.approval_ok(body.approvalRef):
        raise AppException(
            "APPROVAL_REF_INVALID",
            sealed.APPROVAL_INVALID,
            422,
            details={"fields": ["approvalRef"]},
        )
    incident = await incident_store.find(db, actor.tenant, body.incidentRef)
    if incident is None:
        raise no_incident()
    include: list[str] = [i for i in store.INCLUDES if i in body.include]
    try:
        content = await store.gather(
            db, actor.tenant, incident, include, body.approvalRef
        )
        data = store.encode(content)
    except Exception as exc:  # noqa: BLE001
        # 저장 실패: 사유 표시, 재시도(같은 요청 번호로 다시 보내도 된다)
        raise AppException(
            "BUNDLE_SAVE_FAILED",
            "자료를 만들거나 저장하지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
            503,
        ) from exc
    hits = store.scan(content)
    seq = (
        await db.scalar(
            select(func.max(SupportBundle.seq)).where(
                SupportBundle.tenant == actor.tenant
            )
        )
        or 0
    ) + 1
    now = clock.now()
    bundle = SupportBundle(
        id=str(uuid4()),
        tenant=actor.tenant,
        seq=seq,
        request_id=str(body.requestId),
        incident_ref=incident_store.label(incident.seq),
        include=include,
        approval_ref=body.approvalRef,
        state=store.CHECK_FAILED if hits else store.AWAITING,
        # 검사에 걸리면 내용은 버리고 걸린 칸의 위치만 남긴다
        content=None if hits else data.decode(),
        digest=None if hits else store.digest(data),
        size=None if hits else len(data),
        check_hits=hits,
        requested_by=actor.ref,
        requested_name=actor.name,
        downloads=0,
        created_at=now,
        updated_at=now,
    )
    db.add(bundle)
    record(
        db,
        actor,
        bundle,
        "EVT-SUPPORT-BUNDLE-CREATE",
        audit_log.CREATE,
        result="DISCARDED" if hits else "AWAITING_EXPORT",
        hits=len(hits),
        digest=bundle.digest,
    )
    await db.commit()
    data_out = store.view(bundle)
    if hits:
        data_out["message"] = DISCARDED
    return reply(data_out, 201)


@router.post("/{ref}/decision")
async def decide(ref: str, body: DecisionIn, actor: Viewer, db: DB) -> JSONResponse:
    """반출 승인 · 거절. 보안담당자만, 자료를 요청한 본인은 못 한다"""
    if roles.SECURITY not in actor.roles:
        raise AppException(
            "BUNDLE_APPROVE_FORBIDDEN", "반출을 승인할 권한이 없습니다.", 403
        )
    bundle = await store.find(db, actor.tenant, ref)
    if bundle is None:
        raise missing()
    if bundle.requested_by == actor.ref:
        raise AppException(
            "BUNDLE_SELF_APPROVAL",
            "본인이 요청한 자료는 승인할 수 없습니다. "
            "다른 보안담당자에게 승인을 요청해 주세요.",
            409,
        )
    if bundle.state != store.AWAITING:
        raise AppException(
            "BUNDLE_STATE",
            "이미 처리한 자료입니다. 최신 상태를 확인해 주세요.",
            409,
        )
    if body.decision == "REJECT" and not body.reason:
        raise AppException(
            "BUNDLE_REASON_REQUIRED",
            "거절 사유를 적어 주세요.",
            422,
            details={"field": "reason"},
        )
    now = clock.now()
    bundle.decided_by = actor.ref
    bundle.decided_name = actor.name
    bundle.decided_at = now
    bundle.updated_at = now
    if body.decision == "APPROVE":
        bundle.state = store.EXPORTED
    else:
        bundle.state = store.REJECTED
        bundle.reject_reason = body.reason
        # 거절한 자료는 남기지 않는다
        bundle.content = None
    record(
        db,
        actor,
        bundle,
        "EVT-SUPPORT-BUNDLE-EXPORT",
        audit_log.UPDATE,
        decision="APPROVED" if body.decision == "APPROVE" else "REJECTED",
        digest=bundle.digest,
    )
    await db.commit()
    return reply(store.view(bundle))


@router.post("/{ref}/download")
async def download(ref: str, actor: Viewer, db: DB) -> JSONResponse:
    """반출 승인된 자료만 내려받는다. 내려받기 전에 파일 이상 여부를 다시 본다

    누를 때마다 새 비밀번호로 암호 ZIP 을 만들어 응답 본문에 한 번 싣는다(⑧-1).
    """
    if actor.external is not None:
        # 외부 지원 계정에는 내려받기 경로가 없다(08.06a ⑦)
        raise AppException(
            "BUNDLE_DOWNLOAD_FORBIDDEN", "자료를 내려받을 권한이 없습니다.", 403
        )
    bundle = await store.find(db, actor.tenant, ref)
    if bundle is None:
        raise missing()
    if bundle.state != store.EXPORTED or bundle.content is None:
        raise AppException(
            "BUNDLE_NOT_APPROVED",
            "반출 승인 전에는 자료를 내려받을 수 없습니다.",
            409,
        )
    data = bundle.content.encode()
    if store.digest(data) != bundle.digest:
        raise AppException(
            "BUNDLE_INTEGRITY",
            "자료가 만든 뒤 바뀌었습니다. 다시 생성해 주세요.",
            409,
        )
    stem = f"support_{store.label(bundle.seq)}_{bundle.incident_ref}"
    file = sealed.seal(f"{stem}.zip", f"{stem}.json", data)
    bundle.downloads += 1
    # 비밀번호는 남기지 않는다. digest 는 자료 내용, sha256 은 내려준 ZIP 의 확인값
    record(
        db,
        actor,
        bundle,
        "EVT-SUPPORT-BUNDLE-EXPORT",
        audit_log.READ,
        decision="DOWNLOADED",
        digest=bundle.digest,
        sha256=file.sha256,
        encryption="AES-256",
    )
    await db.commit()
    return reply(file.view())
