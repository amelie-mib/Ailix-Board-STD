"""ADM 01 운영 현황: 01.01 운영 현황, 01.02 알림 상세와 조치 이력, 01.03 이용 현황

값을 받지 못한 것은 0 이나 정상으로 내리지 않는다(TEST-ADM-OV-01). 문의번호 찾기
결과와 이용 현황에는 환자 정보, 파일명, 문서 내용, 의료진 개인 단위 값이 없다.
"""

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from app.config import settings
from app.dependencies.console import Actor, ConsoleActor, require_roles
from app.dependencies.locale import request_locale
from app.exceptions import AppException
from app.i18n import text
from app.models.local_account import LocalAccount
from app.routers.console_accounts import DB, record, reply
from app.services import audit_log, clock, csv_export
from app.services.console import (
    accounts,
    alert_rules,
    alerts,
    intake,
    overview,
    policy,
    roles,
    usage,
)
from app.services.console import incidents as incident_store

router = APIRouter(prefix="/api/v1/console", tags=["console-overview"])
AlertViewer = Annotated[
    ConsoleActor, Depends(require_roles(roles.OPERATOR, roles.SYSTEM))
]
UsageViewer = Annotated[
    ConsoleActor, Depends(require_roles(roles.OPERATOR, roles.SECURITY))
]
Locale = Annotated[str, Depends(request_locale)]
# 01.02 담당 지정을 할 수 있는 역할(화면을 여는 역할과 같다)
ASSIGNERS = frozenset({roles.OPERATOR, roles.SYSTEM})
# 01.02 ⑦ 처리 작업 보기: 알림 원인마다 04.01 의 필터 칩
ALERT_JOBS_CHIP = {alerts.CUTOFF_PROCESSING: "TODAY"}


# ---------------------------------------------------------------- 01.01


@router.get("/overview")
async def get_overview(actor: Actor, db: DB) -> JSONResponse:
    """API-ADM-OVERVIEW-01 GET. 확인 항목은 요청한 역할 기준으로 서버가 거른다"""
    tenant = actor.tenant
    now = clock.now()
    config = await intake.applied(db, tenant)
    # ② 자동 인입 병원만. 판정하지 못하면 None(확인 불가)
    ready = await overview.readiness(db, tenant) if config.auto else None
    tiles = [
        await overview.jobs_tile(db, tenant),
        await overview.service_tile(db, tenant, config),
        overview.storage_tile(
            (await alert_rules.applied(db, tenant)).storage_warn_percent
        ),
    ]
    body: dict[str, Any] = {
        "observedAt": overview.iso(now),
        "autoIntake": config.auto,
        "readiness": ready.view() if ready is not None else None,
        "tiles": tiles,
        "todos": await overview.todos(
            db,
            tenant,
            actor.roles,
            config,
            await overview.approval_todos(db, tenant, actor),
        ),
        "deletions": await overview.deletion_rows(db, tenant, actor.roles),
        # ⑧ 외부 지원 계정 사용 중(08.06a 를 여는 역할에게만). 없으면 구역 숨김
        "supportAccounts": await overview.support_accounts(db, tenant)
        if actor.roles & roles.SCREENS["/console/support/vendor"][1]
        else [],
        "usageVisible": bool(actor.roles & roles.SCREENS["/console/usage"][1]),
    }
    record(
        db,
        actor,
        tenant,
        "OPS_HOME_VIEWED",
        audit_log.READ,
        roles=sorted(actor.roles),
    )
    await db.commit()
    return reply(body)


@router.get("/overview/lookup")
async def lookup(
    actor: Actor,
    db: DB,
    ref: Annotated[str, Query(min_length=1, max_length=40)],
) -> JSONResponse:
    """API-ADM-LOOKUP-01 GET. 종류, 발생 시각, 도착 화면만(본문과 파일명 없음)"""
    value = ref.strip()
    if not value:
        raise AppException(
            "INVALID_REF", "번호를 입력해 주세요.", 422, {"field": "ref"}
        )
    found = await overview.lookup(db, actor.tenant, value)
    record(
        db,
        actor,
        actor.tenant,
        "INQUIRY_SEARCHED",
        audit_log.READ,
        # 번호 원문은 남기지 않는다. 번호 종류와 결과 종류만
        refKind=overview.ref_kind(value),
        resultKind=found.kind if found else None,
    )
    await db.commit()
    if found is None:
        raise AppException(
            "LOOKUP_NOT_FOUND",
            "이 번호로 찾은 기록이 없습니다. 번호를 다시 확인해 주세요.",
            404,
        )
    return reply(found.view(actor.roles))


# ---------------------------------------------------------------- 01.02


def alert_not_found() -> AppException:
    return AppException("ALERT_NOT_FOUND", "알림을 찾을 수 없습니다.", 404)


async def assignees(db: DB, tenant: str) -> list[LocalAccount]:
    """같은 병원 운영 역할 계정 중 사용 중인 계정"""
    now = clock.now()
    controls = await accounts.controls(db, tenant)
    rows = await db.scalars(
        select(LocalAccount)
        .where(LocalAccount.tenant == tenant)
        .order_by(LocalAccount.display, LocalAccount.login)
    )
    return [
        r
        for r in rows
        if any(role in roles.OPS_ROLES for role in r.ops_roles or [])
        and accounts.status(r, controls.get(accounts.reference(r)), now)
        == accounts.ACTIVE
    ]


def person(row: LocalAccount, locale: str) -> dict[str, Any]:
    return {
        "ref": accounts.reference(row),
        "name": row.display,
        "roles": [
            text(accounts.OPS_LABEL[r], locale)
            for r in roles.OPS_ROLES
            if r in (row.ops_roles or [])
        ],
    }


async def alert_view(
    db: DB, actor: ConsoleActor, alert: Any, locale: str
) -> dict[str, Any]:
    tenant = actor.tenant
    everyone = {
        accounts.reference(r): r
        for r in await db.scalars(
            select(LocalAccount).where(LocalAccount.tenant == tenant)
        )
    }

    def name(ref: str | None) -> str | None:
        row = everyone.get(ref or "")
        return row.display if row else None

    events = await alerts.events_of(db, alert)
    can_assign = bool(actor.roles & ASSIGNERS) and alert.status in alerts.ACTIVE
    chip = ALERT_JOBS_CHIP.get(alert.code)
    # 원인: 이어진 08.01 장애 기록의 제목과 원인 영역(Q-174). 없으면 '원인 확인 전'
    linked = await incident_store.find(db, tenant, alert.cause) if alert.cause else None
    cause = (
        {"ref": alert.cause, "title": linked.title, "causeArea": linked.cause_area}
        if linked is not None
        else None
    )
    return {
        "ref": alerts.label(alert.seq),
        "code": alert.code,
        "level": alert.level,
        "status": alert.status,
        # 장애 기록을 잇기 전에는 비운다. 화면은 '아직 원인 확인 전'(TEST-ADM-AL-01)
        "cause": cause,
        "impact": list(alert.impact or []),
        "assignee": {"ref": alert.assignee_ref, "name": name(alert.assignee_ref)}
        if alert.assignee_ref
        else None,
        "version": alert.version,
        "firstAt": overview.iso(alert.first_at),
        "lastAt": overview.iso(alert.last_at),
        "events": [
            {
                "at": overview.iso(e.at),
                "event": e.event,
                "result": e.result,
                "count": e.count,
                "actorName": name(e.actor_ref),
                "assigneeName": name(e.result) if e.event == alerts.ASSIGNED else None,
                "note": e.note,
            }
            for e in events
        ],
        "collection": alerts.collection(tenant),
        "canAssign": can_assign,
        "assignees": [person(r, locale) for r in await assignees(db, tenant)]
        if can_assign
        else [],
        "jobsHref": f"/console/jobs?chip={chip}" if chip else "/console/jobs",
    }


@router.get("/alerts/{ref}")
async def get_alert(
    ref: str, actor: AlertViewer, db: DB, locale: Locale
) -> JSONResponse:
    """API-ADM-ALERT-01 GET. 원인, 영향, 이벤트, 담당, 버전"""
    alert = await alerts.by_ref(db, actor.tenant, ref)
    if alert is None:
        raise alert_not_found()
    return reply(await alert_view(db, actor, alert, locale))


class AssignBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assigneeRef: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    note: Annotated[str, StringConstraints(max_length=500)] | None = None
    expectedVersion: int = Field(ge=1)
    requestId: Annotated[str, StringConstraints(min_length=1, max_length=64)]


@router.post("/alerts/{ref}/assign")
async def assign_alert(
    ref: str, body: AssignBody, actor: AlertViewer, db: DB, locale: Locale
) -> JSONResponse:
    """01.02 ⑥ 담당 지정. 버전이 다르면 409, 같은 병원 운영 역할이 아니면 422"""
    tenant = actor.tenant
    alert = await alerts.by_ref(db, tenant, ref)
    if alert is None:
        raise alert_not_found()
    if not actor.roles & ASSIGNERS:
        raise AppException("ROLE_REQUIRED", "담당자를 지정할 권한이 없습니다.", 403)
    if alert.status not in alerts.ACTIVE:
        raise AppException("ALERT_CLOSED", "이미 끝난 알림입니다.", 409)
    if alert.version != body.expectedVersion:
        raise AppException(
            "VERSION_CONFLICT",
            "다른 담당자가 먼저 변경했습니다. 최신 내용을 불러왔습니다.",
            409,
            {"version": alert.version},
        )
    chosen = {accounts.reference(r): r for r in await assignees(db, tenant)}
    if body.assigneeRef not in chosen:
        raise AppException(
            "ASSIGNEE_NOT_ALLOWED",
            "같은 병원 운영 역할 계정만 담당자로 지정할 수 있습니다.",
            422,
            {"field": "assigneeRef"},
        )
    now = clock.now()
    before = alert.status
    alert.assignee_ref = body.assigneeRef
    alert.version += 1
    alerts.add_event(
        db, alert, alerts.ASSIGNED, now, result=body.assigneeRef, actor_ref=actor.ref
    )
    label = alerts.label(alert.seq)
    record(
        db,
        actor,
        label,
        "ALERT_ASSIGNED",
        alert=label,
        assignee=body.assigneeRef,
        requestId=body.requestId,
    )
    if before == alerts.OPEN:
        alert.status = alerts.ACTING
        alerts.add_event(
            db, alert, alerts.STATUS, now, result=alerts.ACTING, actor_ref=actor.ref
        )
        record(
            db,
            actor,
            label,
            "ALERT_STATUS_CHANGED",
            alert=label,
            before=before,
            after=alerts.ACTING,
        )
    note = (body.note or "").strip()
    if note:
        alerts.add_event(db, alert, alerts.NOTE, now, actor_ref=actor.ref, note=note)
        # 메모 원문은 알림 이벤트(운영 기록)에만 둔다. 감사에는 길이만
        record(db, actor, label, "ALERT_NOTE", alert=label, length=len(note))
    await db.commit()
    return reply(await alert_view(db, actor, alert, locale))


# ---------------------------------------------------------------- 01.03


def period_error(code: str) -> AppException:
    messages = {
        "PERIOD_REQUIRED": "기간의 시작과 끝을 입력해 주세요.",
        "INVALID_PERIOD": "기간의 끝이 시작보다 앞입니다.",
        "PERIOD_AFTER_AS_OF": "집계 기준 시각 뒤의 날짜는 고를 수 없습니다.",
        "PERIOD_TOO_LONG": f"기간은 {usage.MAX_DAYS}일 안으로 골라 주세요.",
    }
    return AppException(code, messages[code], 422, {"field": "to"})


async def usage_result(
    db: DB,
    actor: ConsoleActor,
    period: str,
    date_from: date | None,
    date_to: date | None,
    dept: str | None,
) -> usage.Result:
    mark = usage.as_of()
    span = usage.window(period, date_from, date_to, mark)
    if isinstance(span, str):
        raise period_error(span)
    try:
        return await usage.collect(
            db,
            actor.tenant,
            span[0],
            span[1],
            mark,
            dept=dept or None,
            questions=await policy.qa_allowed(db),
        )
    except AppException:
        raise
    except Exception as error:  # noqa: BLE001
        last = usage.last_success(actor.tenant)
        raise AppException(
            "USAGE_FAILED",
            "이용 현황을 집계하지 못했습니다. 다시 시도해 주세요.",
            503,
            {"lastSuccessAt": last.isoformat(timespec="seconds") if last else None},
        ) from error


Period = Annotated[Literal["4w", "3m", "custom"], Query()]
From = Annotated[date | None, Query(alias="from")]
To = Annotated[date | None, Query(alias="to")]
Dept = Annotated[str | None, Query(max_length=80)]


@router.get("/usage")
async def get_usage(
    actor: UsageViewer,
    db: DB,
    period: Period = "4w",
    date_from: From = None,
    date_to: To = None,
    dept: Dept = None,
) -> JSONResponse:
    """API-ADM-USAGE-01 GET. 건수만, 개인 단위 값 없음"""
    found = await usage_result(db, actor, period, date_from, date_to, dept)
    record(
        db,
        actor,
        actor.tenant,
        "USAGE_VIEWED",
        audit_log.READ,
        period=period,
        dateFrom=found.start.isoformat(),
        dateTo=found.end.isoformat(),
        dept=dept or None,
    )
    await db.commit()
    return reply(found.view())


@router.get("/usage.csv")
async def export_usage(
    actor: UsageViewer,
    db: DB,
    locale: Locale,
    period: Period = "4w",
    date_from: From = None,
    date_to: To = None,
    dept: Dept = None,
) -> Response:
    """API-ADM-USAGE-02 GET 파일. 표 그대로(건수만)"""
    found = await usage_result(db, actor, period, date_from, date_to, dept)
    if found.small_dept:
        raise AppException(
            "DEPT_TOO_SMALL",
            "이 진료과는 인원이 적어 진료과별 값을 보여 주지 않습니다.",
            422,
            {"field": "dept"},
        )
    head = [
        text("console.usage.col_dept", locale),
        text("console.usage.col_scheduled", locale),
        text("console.usage.col_ready", locale),
        text("console.usage.col_opened", locale),
        text("console.usage.col_approved", locale),
        text("console.usage.col_copied", locale),
    ]
    if found.questions:
        head.append(text("console.usage.col_questions", locale))
    lines = [csv_export.line(head)]
    for row in found.rows:
        view = found.row_view(row)
        name = (
            text(
                "console.usage.other",
                locale,
                n=settings.mediup_console_usage_min_dept_clinicians,
            )
            if row.dept == usage.OTHER
            else row.dept
        )
        rate = view["readyRate"]
        ready = f"{row.ready}({rate}%)" if rate is not None else f"{row.ready}(–)"
        cells = [
            csv_export.cell(name),
            str(row.scheduled),
            ready,
            str(row.opened),
            str(row.approved),
            str(row.copied),
        ]
        if found.questions:
            cells.append(str(row.questions))
        lines.append(csv_export.line(cells))
    record(
        db,
        actor,
        actor.tenant,
        "USAGE_EXPORTED",
        audit_log.READ,
        period=period,
        dateFrom=found.start.isoformat(),
        dateTo=found.end.isoformat(),
        dept=dept or None,
    )
    await db.commit()
    filename = f"usage_{found.start:%Y%m%d}_{found.end:%Y%m%d}.csv"
    return Response(
        csv_export.BOM + "".join(lines),
        media_type="text/csv; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
