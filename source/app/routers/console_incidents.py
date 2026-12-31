"""운영콘솔 기술 지원과 장애 기록 API (ADM 08.01)

API-ADM-INC-01(가칭). 실제 경로는 docs/api-map.md.
운영자와 시스템관리자가 장애 기록을 만들고 조치를 쌓는다. 외부 연결 없이 기록하고
조회한다. 04.05 [장애 기록 만들기]로 만든 기록은 그 문의번호와 연결하고, 같은 구성
요소의 진행 중 장애가 있으면 새로 만들기 전에 알린다(기존 장애에 연결).
감사 EVT-INCIDENT-CREATE · EVT-INCIDENT-UPDATE 에는 메모 본문을 남기지 않는다.
"""

from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update

from app.config import settings
from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import ErrorRecord, Incident
from app.routers.console_accounts import DB, reply
from app.services import audit_log, clock
from app.services.console import alerts, health, roles
from app.services.console import incidents as store

router = APIRouter(prefix="/api/v1/console/incidents", include_in_schema=False)
# 외부 지원 임시 계정(08.06a)은 '장애 기록'을 허용받았으면 조회만(쓰기는 막힌다)
Staff = Annotated[
    ConsoleActor,
    Depends(require_roles(roles.OPERATOR, roles.SYSTEM, vendor_menu="INCIDENTS")),
]
ENTITY = "Incident"
PAGE = 100

Kind = Literal["INCIDENT", "INSTALL_CHECK"]
State = Literal["RECEIVED", "INVESTIGATING", "WAITING", "ACTING", "VERIFYING", "CLOSED"]
Cause = Literal["PRODUCT", "ENGINE", "HOSPITAL", "JOINT"]
MEMO_WARNING = (
    "메모에 환자 정보가 포함된 것 같습니다. 문서 접수번호로 바꿔 적어 주세요."
)


def missing() -> AppException:
    return AppException("INCIDENT_NOT_FOUND", "장애 기록을 찾을 수 없습니다.", 404)


def suspect() -> AppException:
    return AppException("INCIDENT_MEMO_SUSPECT", MEMO_WARNING, 409)


class CreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requestId: UUID
    title: str = Field(min_length=1, max_length=60)
    component: str | None = Field(default=None, max_length=32)
    causeArea: Cause | None = None
    memo: str = Field(default="", max_length=1000)
    errorRef: str | None = Field(default=None, max_length=32)
    # 01.02 알림의 원인을 이 장애 기록으로 적는다(ALT-n, PO 결정 Q-174)
    alertRef: str | None = Field(default=None, max_length=16)
    # 중복 장애: 기존 장애에 연결하거나(linkTo), 알고도 새로 만든다(forceNew)
    linkTo: str | None = Field(default=None, max_length=16)
    forceNew: bool = False
    allowSuspect: bool = False


class ActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=1)
    state: State | None = None
    causeArea: Cause | None = None
    ownerSubject: str | None = Field(default=None, max_length=64)
    memo: str = Field(default="", max_length=1000)
    # 지원 연결 실패: 연락 경로와 시각을 남긴다(메모가 연락 경로)
    contactFailed: bool = False
    allowSuspect: bool = False


def record(
    db: DB, actor: ConsoleActor, inc: Incident, event: str, **detail: object
) -> None:
    audit_log.record(
        db,
        audit_log.CREATE if event == "EVT-INCIDENT-CREATE" else audit_log.UPDATE,
        inc.id,
        actor=actor.login,
        entity=ENTITY,
        detail={
            "event": event,
            "tenant": actor.tenant,
            "incidentRef": store.label(inc.seq),
            **detail,
        },
        principal_ref=actor.ref,
    )


def can(actor: ConsoleActor) -> dict[str, bool]:
    return {
        "edit": bool(actor.roles & store.STAFF),
        # ⑩ 08.02 는 시스템관리자 · 보안담당자 화면
        "bundle": bool(actor.roles & roles.SCREENS["/console/support/bundles"][1]),
    }


async def link_error(
    db: DB, actor: ConsoleActor, inc: Incident, error_ref: str
) -> bool:
    """04.05 문의번호를 장애 기록과 묶는다. 같은 원인 묶음 전체에 참조를 단다"""
    ref = error_ref.strip().upper()
    found: ErrorRecord | None = await db.scalar(
        select(ErrorRecord).where(
            ErrorRecord.tenant == actor.tenant, ErrorRecord.error_ref == ref
        )
    )
    if found is None:
        raise AppException(
            "ERROR_REF_UNKNOWN",
            "문의번호를 찾을 수 없습니다. 번호를 확인해 주세요.",
            422,
        )
    await db.execute(
        update(ErrorRecord)
        .where(
            ErrorRecord.tenant == actor.tenant,
            ErrorRecord.group_ref == found.group_ref,
        )
        .values(incident_ref=store.label(inc.seq))
    )
    if ref not in (inc.error_refs or []):
        inc.error_refs = [*(inc.error_refs or []), ref]
    # 04.05 감사 INCIDENT_LINKED(errorRef, incidentRef)
    record(db, actor, inc, "INCIDENT_LINKED", errorRef=ref)
    return True


def note_from_health(
    db: DB, actor: ConsoleActor, inc: Incident, component: str | None
) -> None:
    """05.02 감사 INCIDENT_NOTE(08.01 연결). 구성 요소만 남기고 메모는 남기지 않는다"""
    if component is not None:
        record(db, actor, inc, "INCIDENT_NOTE", component=component)


async def link_alert(db: DB, actor: ConsoleActor, inc: Incident, alert_ref: str) -> str:
    """01.02 알림에 이 장애 기록을 잇는다. 배너는 그 원인 요약을 보인다"""
    alert = await alerts.by_ref(db, actor.tenant, alert_ref)
    if alert is None:
        raise AppException(
            "ALERT_REF_UNKNOWN",
            "알림 번호를 찾을 수 없습니다. 번호를 확인해 주세요.",
            422,
        )
    ref = store.label(inc.seq)
    alert.cause = ref
    alerts.add_event(
        db, alert, alerts.LINKED, clock.now(), result=ref, actor_ref=actor.ref
    )
    return alerts.label(alert.seq)


@router.get("")
async def list_incidents(
    actor: Staff,
    db: DB,
    kind: Annotated[Kind, Query(alias="type")] = "INCIDENT",
) -> JSONResponse:
    known = await store.people(db, actor.tenant)
    rows = list(
        await db.scalars(
            select(Incident)
            .where(Incident.tenant == actor.tenant, Incident.kind == kind)
            .order_by(Incident.seq.desc())
            .limit(PAGE)
        )
    )
    open_count = await db.scalar(
        select(func.count())
        .select_from(Incident)
        .where(
            Incident.tenant == actor.tenant,
            Incident.kind == store.INCIDENT,
            Incident.state != store.CLOSED,
        )
    )
    return reply(
        {
            "items": [store.view(r, known) for r in rows],
            "openCount": int(open_count or 0),
            "team": settings.mediup_support_team,
            "can": can(actor),
        }
    )


@router.get("/owners")
async def owners(actor: Staff, db: DB) -> JSONResponse:
    """담당자로 고를 수 있는 계정(운영자 · 시스템관리자, 쓰는 중)"""
    known = await store.people(db, actor.tenant)
    return reply(
        {
            "items": [
                store.person(r)
                for r in sorted(known.values(), key=lambda r: r.display)
                if store.staff(r)
            ]
        }
    )


@router.get("/{ref}")
async def detail(ref: str, actor: Staff, db: DB) -> JSONResponse:
    inc = await store.find(db, actor.tenant, ref)
    if inc is None:
        raise missing()
    known = await store.people(db, actor.tenant)
    return reply({**store.view(inc, known, full=True), "can": can(actor)})


@router.post("")
async def create(body: CreateIn, actor: Staff, db: DB) -> JSONResponse:
    """장애 기록 만들기(05.02 ⑨, 04.05). 같은 요청 번호는 한 건"""
    known = await store.people(db, actor.tenant)
    again: Incident | None = await db.scalar(
        select(Incident).where(
            Incident.tenant == actor.tenant,
            Incident.request_id == str(body.requestId),
        )
    )
    if again is not None:
        return reply(store.view(again, known, full=True))
    if body.component is not None and not health.is_known(body.component):
        raise AppException("COMPONENT_UNKNOWN", "구성 요소를 확인해 주세요.", 422)
    if not body.allowSuspect and store.long_number(body.title, body.memo):
        raise suspect()
    name = actor.name

    if body.linkTo:
        target = await store.find(db, actor.tenant, body.linkTo)
        if target is None or target.state == store.CLOSED:
            raise missing()
        target.actions = [
            *(target.actions or []),
            store.action(name, store.LINK, note=body.memo or None),
        ]
        if body.errorRef:
            await link_error(db, actor, target, body.errorRef)
        alert_ref = (
            await link_alert(db, actor, target, body.alertRef)
            if body.alertRef
            else None
        )
        note_from_health(db, actor, target, body.component)
        target.version += 1
        target.updated_at = clock.now()
        record(
            db,
            actor,
            target,
            "EVT-INCIDENT-UPDATE",
            changes=["link"],
            errorRef=body.errorRef,
            alertRef=alert_ref,
        )
        await db.commit()
        return reply(store.view(target, known, full=True))

    if not body.forceNew:
        same = await store.open_for(db, actor.tenant, body.component)
        if same is not None:
            raise AppException(
                "INCIDENT_DUPLICATE",
                "같은 구성 요소의 진행 중 장애가 있습니다.",
                409,
                details={"ref": store.label(same.seq), "title": same.title},
            )
    seq = (
        await db.scalar(
            select(func.max(Incident.seq)).where(Incident.tenant == actor.tenant)
        )
        or 0
    ) + 1
    now = clock.now()
    owner = actor.subject if actor.roles & store.STAFF else None
    inc = Incident(
        id=str(uuid4()),
        tenant=actor.tenant,
        seq=seq,
        request_id=str(body.requestId),
        kind=store.INCIDENT,
        title=body.title,
        component=body.component,
        cause_area=body.causeArea,
        state=store.RECEIVED,
        owner_subject=owner,
        created_by=actor.ref,
        error_refs=[],
        actions=[
            store.action(
                name, store.CREATE, state=store.RECEIVED, note=body.memo or None
            )
        ],
        version=1,
        created_at=now,
        updated_at=now,
    )
    db.add(inc)
    await db.flush()
    if body.errorRef:
        await link_error(db, actor, inc, body.errorRef)
    alert_ref = (
        await link_alert(db, actor, inc, body.alertRef) if body.alertRef else None
    )
    record(
        db,
        actor,
        inc,
        "EVT-INCIDENT-CREATE",
        type=inc.kind,
        component=inc.component,
        causeArea=inc.cause_area,
        errorRef=body.errorRef,
        alertRef=alert_ref,
    )
    note_from_health(db, actor, inc, body.component)
    await db.commit()
    return reply(store.view(inc, known, full=True), 201)


@router.post("/{ref}/actions")
async def act(ref: str, body: ActionIn, actor: Staff, db: DB) -> JSONResponse:
    """⑧ 상세 패널의 조치 기록: 상태, 원인 영역, 담당자, 메모, 지원 연결 실패"""
    inc = await store.find(db, actor.tenant, ref)
    if inc is None:
        raise missing()
    if inc.version != body.version:
        raise AppException(
            "INCIDENT_CHANGED",
            "다른 변경이 반영됐습니다. 최신 기록을 확인해 주세요.",
            409,
        )
    if inc.state == store.CLOSED:
        raise AppException(
            "INCIDENT_CLOSED",
            "종결한 장애는 바꿀 수 없습니다. 새로 기록해 주세요.",
            422,
        )
    if body.contactFailed and not body.memo:
        raise AppException("CONTACT_ROUTE_REQUIRED", "연락한 경로를 적어 주세요.", 422)
    if not body.allowSuspect and store.long_number(body.memo):
        raise suspect()
    known = await store.people(db, actor.tenant)
    name = actor.name
    entries: list[dict[str, Any]] = []
    changes: list[str] = []
    detail: dict[str, Any] = {}
    if body.state and body.state != inc.state:
        detail.update({"from": inc.state, "to": body.state})
        inc.state = body.state
        inc.closed_at = clock.now() if body.state == store.CLOSED else None
        entries.append(store.action(name, store.STATE, state=body.state))
        changes.append("state")
    if body.causeArea and body.causeArea != inc.cause_area:
        inc.cause_area = body.causeArea
        entries.append(store.action(name, store.CAUSE, note=body.causeArea))
        changes.append("causeArea")
    if body.ownerSubject and body.ownerSubject != inc.owner_subject:
        if not store.staff(known.get(body.ownerSubject)):
            raise AppException(
                "OWNER_INVALID",
                "담당자로 지정할 수 없는 계정입니다. "
                "운영자나 시스템관리자를 골라 주세요.",
                422,
            )
        inc.owner_subject = body.ownerSubject
        entries.append(
            store.action(name, store.OWNER, note=known[body.ownerSubject].display)
        )
        changes.append("owner")
    if body.memo:
        kind = store.CONTACT if body.contactFailed else store.NOTE
        entries.append(store.action(name, kind, note=body.memo))
        changes.append("contact" if body.contactFailed else "note")
    if not entries:
        return reply({**store.view(inc, known, full=True), "can": can(actor)})
    inc.actions = [*(inc.actions or []), *entries]
    inc.version += 1
    inc.updated_at = clock.now()
    record(db, actor, inc, "EVT-INCIDENT-UPDATE", changes=changes, **detail)
    await db.commit()
    return reply({**store.view(inc, known, full=True), "can": can(actor)})
