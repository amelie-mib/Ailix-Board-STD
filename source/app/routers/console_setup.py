"""운영콘솔 설치와 운영 준비 점검 API (ADM 07.06)

API-ADM-SETUP-01(가칭). 실제 경로는 docs/api-map.md. 시스템관리자 화면이고 외부 지원
임시 계정(08.06a)은 '설치 점검'을 허용받았으면 조회만 한다. 인터넷 없이 점검과 기록이
된다(TEST-ADM-SETUP-01). [점검 결과 기록]은 08.01 '설치 점검' 기록을 새로 만든다.
증빙은 참조 번호만 받는다(파일 · 본문 없음).
"""

import logging
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import Incident, SetupChecklist, VendorAccount
from app.models.local_account import LocalAccount
from app.routers.console_accounts import DB, reply
from app.routers.console_policy import chat_enabled
from app.services import audit_log, clock, engine_cleanup
from app.services.console import (
    engine_check,
    incidents,
    licenses,
    policy,
    retention,
    roles,
    setup,
)
from app.services.console import settings as hospital

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/console/setup", include_in_schema=False)
Reader = Annotated[
    ConsoleActor, Depends(require_roles(roles.SYSTEM, vendor_menu="INSTALL"))
]
Admin = Annotated[ConsoleActor, Depends(require_roles(roles.SYSTEM))]
ENTITY = "SetupChecklist"
State = Literal["CHECK", "DONE", "NA", "PROBLEM"]


def record(db: DB, actor: ConsoleActor, event: str, **detail: object) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        actor.tenant,
        actor=actor.login,
        entity=ENTITY,
        detail={"event": event, "tenant": actor.tenant, **detail},
        principal_ref=actor.ref,
    )


async def hints(db: DB, tenant: str) -> dict[str, Any]:
    """현장 확인을 돕는 시스템 값(⑪ ⑬ ⑰ ⑳). 상태는 사람이 정한다"""
    now = clock.now()
    vendors = await db.scalar(
        select(func.count())
        .select_from(VendorAccount)
        .where(
            VendorAccount.tenant == tenant,
            VendorAccount.state == "ACTIVE",
            VendorAccount.expires_at > now,
        )
    )
    clinicians = await db.scalar(
        select(func.count())
        .select_from(LocalAccount)
        .where(LocalAccount.tenant == tenant, LocalAccount.role == "clinician")
    )
    value = await policy.applied_value(db, tenant, retention.AREA)
    unset = [n for n in retention.CLASSES if not retention.is_set(value["classes"][n])]
    applied = await hospital.applied(db, tenant)
    return {
        "activeVendorAccounts": int(vendors or 0),
        "clinicianAccounts": int(clinicians or 0),
        "retentionUnset": unset,
        "dualRoleConsole": applied.dual_role_console,
        "engineMaxFileSizeMB": policy.engine_max_mb(),
        "chatEnabled": chat_enabled(),
    }


async def view(db: DB, actor: ConsoleActor) -> dict[str, Any]:
    row = await setup.sheet(db, actor.tenant)
    today = clock.today()
    last = await db.scalar(
        select(Incident)
        .where(
            Incident.tenant == actor.tenant, Incident.kind == incidents.INSTALL_CHECK
        )
        .order_by(Incident.seq.desc())
        .limit(1)
    )
    return {
        "items": [
            {
                "key": i.key,
                "mark": i.mark,
                "group": i.group,
                "naAllowed": i.na,
                **setup.item_state(row, i.key),
            }
            for i in setup.ITEMS
        ],
        "groups": {g: setup.group_state(row, g) for g in setup.GROUPS},
        "ready": setup.ready(row),
        # ⑳-1 엔진 사본 정리 확인의 실행 상태(점검으로만 확인 완료)
        "engineCheck": engine_check.view(row),
        "remaining": setup.remaining(row),
        "certificates": licenses.certificates(row.certificates or [], today),
        "hints": await hints(db, actor.tenant),
        "version": row.version,
        "updatedAt": clock.aware(row.updated_at).isoformat()
        if row.updated_at
        else None,
        "lastRecord": incidents.label(last.seq) if last else None,
        "can": {"edit": actor.external is None},
    }


@router.get("")
async def get_setup(actor: Reader, db: DB) -> JSONResponse:
    return reply(await view(db, actor))


async def writable(db: DB, tenant: str, version: int) -> SetupChecklist:
    row = await db.get(SetupChecklist, tenant)
    current = row.version if row else 0
    if current != version:
        raise AppException(
            "SETUP_CHANGED",
            "다른 변경이 반영됐습니다. 최신 점검 내용을 확인해 주세요.",
            409,
        )
    if row is None:
        row = SetupChecklist(tenant=tenant, items={}, certificates=[], version=0)
        db.add(row)
    return row


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=0)
    state: State
    owner: str = Field(default="", max_length=80)
    checkedOn: date | None = None
    evidenceRef: str = Field(default="", max_length=64)
    # ⑬ 보존 기간을 비워 둔 사유(병원 책임자), ⑯-4 병원의 계정 잠금 기준
    reason: str = Field(default="", max_length=200)
    # ⑳ 엔진 설정 기록(글로 적는 칸): 파싱 모드, 위치 단위(location_granularity)
    parseMode: str = Field(default="", max_length=40)
    locationUnit: str = Field(default="", max_length=40)


@router.put("/items/{key}")
async def save_item(key: str, body: ItemIn, actor: Admin, db: DB) -> JSONResponse:
    item = setup.BY_KEY.get(key)
    if item is None:
        raise AppException("SETUP_ITEM_UNKNOWN", "점검 항목을 찾을 수 없습니다.", 404)
    if body.state == setup.NA and not item.na:
        raise AppException(
            "SETUP_NA_NOT_ALLOWED", "이 항목은 해당 없음으로 둘 수 없습니다.", 422
        )
    if body.state == setup.DONE and not body.owner:
        raise AppException(
            "SETUP_OWNER_REQUIRED", "확인자를 입력해 주세요.", 422, {"field": "owner"}
        )
    if key == engine_check.KEY and body.state == setup.DONE:
        # ⑳-1 은 점검을 실행해 결과로만 확인 완료가 된다(Q-292)
        raise AppException(
            "ENGINE_CHECK_REQUIRED",
            "엔진 사본 정리 확인을 실행해 결과를 확인해 주세요.",
            422,
        )
    if body.checkedOn is not None and body.checkedOn > clock.today():
        raise AppException(
            "SETUP_DATE_FUTURE", "확인일을 확인해 주세요.", 422, {"field": "checkedOn"}
        )
    if key == "retention" and body.state == setup.DONE and not body.reason:
        found = await hints(db, actor.tenant)
        if found["retentionUnset"]:
            raise AppException(
                "RETENTION_REASON_REQUIRED",
                setup.RETENTION_REASON,
                422,
                {"field": "reason", "unset": found["retentionUnset"]},
            )
    if key == "folder_lockout" and body.state == setup.DONE and not body.reason:
        raise AppException(
            "LOCKOUT_RULE_REQUIRED", setup.LOCKOUT_REASON, 422, {"field": "reason"}
        )
    row = await writable(db, actor.tenant, body.version)
    items = dict(row.items or {})
    before = items.get(key, {}).get("state", setup.CHECK)
    before_run = (items.get(key) or {}).get("run")
    items[key] = {
        "state": body.state,
        "owner": body.owner or None,
        "checkedOn": body.checkedOn.isoformat() if body.checkedOn else None,
        "evidenceRef": body.evidenceRef or None,
        "reason": body.reason or None,
    }
    if key == engine_check.KEY and before_run:
        # 손으로 적어도 마지막 점검 실행 기록은 남긴다
        items[key]["run"] = before_run
    if key == "engine_limit":
        items[key]["parseMode"] = body.parseMode or None
        items[key]["locationUnit"] = body.locationUnit or None
    row.items = items
    row.version += 1
    row.updated_by = actor.ref
    row.updated_at = clock.now()
    record(
        db,
        actor,
        "EVT-SETUP-CHECK",
        stage="ITEM",
        item=key,
        before=before,
        after=body.state,
        evidenceRef=body.evidenceRef or None,
    )
    await db.commit()
    return reply(await view(db, actor))


# ------------------------------------------------ ⑳-1 엔진 사본 정리 확인


async def _run_check(
    maker: async_sessionmaker[AsyncSession], tenant: str, by: str, login: str
) -> None:
    """[점검 실행]의 엔진 호출. 응답을 보낸 뒤 돈다. 실패하면 끊긴 실행으로 적는다"""
    async with maker() as db:
        try:
            found = await engine_check.run(db, tenant, by)
        except Exception:  # noqa: BLE001 - 사유 코드만 남긴다
            logger.exception("엔진 사본 정리 확인 실행 실패")
            await db.rollback()
            row = await setup.sheet(db, tenant)
            if row not in db:
                db.add(row)
            engine_check.mark_interrupted(row, by)
            found = engine_check.run_of(row)
        audit_log.record(
            db,
            audit_log.UPDATE,
            tenant,
            actor=login,
            entity=ENTITY,
            detail={
                "event": "EVT-SETUP-CHECK",
                "tenant": tenant,
                "stage": "ENGINE_RUN",
                "item": engine_check.KEY,
                "jobIds": found.get("jobIds") or [],
                "result": found.get("result"),
            },
            principal_ref=by,
        )
        await db.commit()


@router.post("/engine-check")
async def engine_check_run(actor: Admin, db: DB, bg: BackgroundTasks) -> JSONResponse:
    """⑳-1 [점검 실행]: 합성 완료 작업과 실패 작업을 만든다. 엔진 호출은 응답 뒤"""
    row = await setup.sheet(db, actor.tenant)
    if engine_check.running(row):
        raise AppException(
            "ENGINE_CHECK_RUNNING", "엔진 사본 정리 확인이 진행 중입니다.", 409
        )
    if row not in db:
        db.add(row)
    engine_check.mark_running(row, actor.ref)
    await db.commit()
    bg.add_task(
        _run_check,
        async_sessionmaker(db.bind, expire_on_commit=False),
        actor.tenant,
        actor.ref,
        actor.login,
    )
    return reply(await view(db, actor), 202)


@router.post("/engine-check/finish")
async def engine_check_finish(actor: Admin, db: DB) -> JSONResponse:
    """⑳-1 [결과 확인]: 다시 조회 시각 뒤 남은 사본과 지운 작업 번호를 보고 적는다"""
    row = await setup.sheet(db, actor.tenant)
    found = engine_check.view(row)
    if found is None or found["state"] != engine_check.SETTLING:
        raise AppException(
            "ENGINE_CHECK_NOT_READY", "엔진 사본 정리 확인을 먼저 실행해 주세요.", 409
        )
    if not found["settled"]:
        raise AppException(
            "ENGINE_CHECK_SETTLING",
            "다시 조회할 시각이 되지 않았습니다. 잠시 뒤 다시 눌러 주세요.",
            409,
            {"settleAt": found["settleAt"]},
        )
    before = engine_check.item_state(row)
    done = await engine_check.finish(db, row, actor.ref)
    if done.get("state") == engine_check.FINISHED:
        # 감사에는 작업 번호와 남은 수만. 파일명과 파일 번호는 없다
        record(
            db,
            actor,
            "ENGINE_STORE_DELETED",
            scope="SETUP_CHECK",
            cleanupTrigger=engine_cleanup.SETUP_CHECK,
            jobIds=done.get("jobIds") or [],
            purgedResponseIds=done.get("purgedResponseIds") or [],
            recheckRemaining=done.get("recheckRemaining"),
            codes=[done["result"]] if done.get("result") else [],
        )
        record(
            db,
            actor,
            "EVT-SETUP-CHECK",
            stage="ITEM",
            item=engine_check.KEY,
            before=before,
            after=engine_check.item_state(row),
            evidenceRef="ENGINE_STORE_DELETED",
        )
    await db.commit()
    return reply(await view(db, actor))


class CertIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60)
    expiresOn: date
    plan: str = Field(default="", max_length=120)


class CertsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)
    certificates: list[CertIn] = Field(max_length=setup.MAX_CERTS)


@router.put("/certificates")
async def save_certificates(body: CertsIn, actor: Admin, db: DB) -> JSONResponse:
    """⑦ 인증서 만료일 입력. 05.03 ⑧ 과 05.04 만료 30일 전 알림이 이 값을 쓴다"""
    names = [c.name for c in body.certificates]
    if len(set(names)) != len(names):
        raise AppException(
            "CERT_DUPLICATE", "같은 이름의 인증서가 있습니다.", 422, {"field": "name"}
        )
    row = await writable(db, actor.tenant, body.version)
    row.certificates = [
        {"name": c.name, "expiresOn": c.expiresOn.isoformat(), "plan": c.plan or None}
        for c in body.certificates
    ]
    row.version += 1
    row.updated_by = actor.ref
    row.updated_at = clock.now()
    record(
        db,
        actor,
        "EVT-SETUP-CHECK",
        stage="CERTIFICATES",
        certificates=[
            {"name": c.name, "expiresOn": c.expiresOn.isoformat()}
            for c in body.certificates
        ],
    )
    await db.commit()
    return reply(await view(db, actor))


class RecordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    version: int = Field(ge=0)


@router.post("/record")
async def record_result(body: RecordIn, actor: Admin, db: DB) -> JSONResponse:
    """⑮ [점검 결과 기록]: 08.01 '설치 점검' 기록을 새로 만든다. 다시 누르면 새 기록
    (같은 requestId 는 한 건)"""
    again = await db.scalar(
        select(Incident).where(
            Incident.tenant == actor.tenant, Incident.request_id == str(body.requestId)
        )
    )
    if again is not None:
        return reply({"ref": incidents.label(again.seq), "message": setup.RECORDED})
    row = await setup.sheet(db, actor.tenant)
    if row.version != body.version:
        raise AppException(
            "SETUP_CHANGED",
            "다른 변경이 반영됐습니다. 최신 점검 내용을 확인해 주세요.",
            409,
        )
    seq = (
        await db.scalar(
            select(func.max(Incident.seq)).where(Incident.tenant == actor.tenant)
        )
        or 0
    ) + 1
    now = clock.now()
    left = setup.remaining(row)
    snapshot = setup.snapshot(row)
    entry = incidents.action(actor.name, incidents.CREATE, state=incidents.CLOSED)
    entry["checklist"] = snapshot
    entry["remaining"] = left
    inc = Incident(
        id=str(uuid4()),
        tenant=actor.tenant,
        seq=seq,
        request_id=str(body.requestId),
        kind=incidents.INSTALL_CHECK,
        title="설치와 운영 준비 점검",
        component=None,
        cause_area=None,
        state=incidents.CLOSED,
        owner_subject=actor.subject,
        created_by=actor.ref,
        error_refs=[],
        actions=[entry],
        version=1,
        created_at=now,
        updated_at=now,
        closed_at=now,
    )
    db.add(inc)
    await db.flush()
    record(
        db,
        actor,
        "EVT-SETUP-CHECK",
        stage="RECORDED",
        incidentRef=incidents.label(seq),
        ready=setup.ready(row),
        remaining=left,
    )
    audit_log.record(
        db,
        audit_log.CREATE,
        inc.id,
        actor=actor.login,
        entity="Incident",
        detail={
            "event": "EVT-INCIDENT-CREATE",
            "tenant": actor.tenant,
            "incidentRef": incidents.label(seq),
            "type": incidents.INSTALL_CHECK,
        },
        principal_ref=actor.ref,
    )
    await db.commit()
    return reply({"ref": incidents.label(seq), "message": setup.RECORDED}, 201)
