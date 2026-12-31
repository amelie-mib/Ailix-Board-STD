"""ADM 05.01 서비스 및 연계 상태 · 05.02 연계 장애 상세

API-ADM-HEALTH-01(가칭) GET /api/v1/console/health → components[](id, status,
observedAt, version, errorCode). API-ADM-HEALTH-02(가칭)
GET /api/v1/console/health/{componentId} → lastHealthyAt, currentStatus, checks[],
impact{ingest, view, chat, login}. 다시 확인은
POST /api/v1/console/health/{componentId}/recheck {requestId}.

05.01 은 시스템관리자 · 운영자, 05.02 는 시스템관리자. 환자 정보와 파일 이름은 없다.
환자 데이터 재처리를 자동으로 돌리지 않는다(복구 뒤 재처리는 사람이 04.03 에서).
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import ProcessingJob
from app.routers.console_accounts import DB, record, reply
from app.services import audit_log, clock
from app.services.console import alert_rules, health, policy, roles
from app.services.console import jobs as store

router = APIRouter(prefix="/api/v1/console/health", tags=["console-health"])
# 외부 지원 임시 계정(08.06a)은 '서비스 상태'를 허용받았으면 조회만
Viewer = Annotated[
    ConsoleActor,
    Depends(require_roles(roles.SYSTEM, roles.OPERATOR, vendor_menu="HEALTH")),
]
Admin = Annotated[ConsoleActor, Depends(require_roles(roles.SYSTEM))]
Detail = Annotated[
    ConsoleActor, Depends(require_roles(roles.SYSTEM, vendor_menu="HEALTH"))
]


class RecheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID


def not_found() -> AppException:
    return AppException("COMPONENT_NOT_FOUND", "구성 요소를 찾을 수 없습니다.", 404)


async def warn_percent(db: DB, tenant: str) -> int | None:
    return (await alert_rules.applied(db, tenant)).storage_warn_percent


def tiles(parts: list[health.Component]) -> dict[str, Any]:
    """② 요약, 질문 ③ 저장소 ④ 병원 연계"""
    by = {p.id: p for p in parts}
    engine = [by[health.SUMMARY], by[health.QUESTION]]
    used = [p for p in engine if p.status != health.UNUSED]
    marks = {p.status for p in used}
    status = next(
        (s for s in (health.CRITICAL, health.UNKNOWN, health.WARNING) if s in marks),
        health.OK,
    )
    seen = [p.observed_at for p in used if p.observed_at]
    return {
        "engine": {
            "status": status,
            "observedAt": health.iso(min(seen)) if seen else None,
        },
        "storage": by[health.STORAGE].view(),
        "emr": {"status": by[health.EMR].status},
    }


@router.get("")
async def health_view(actor: Viewer, db: DB) -> JSONResponse:
    """05.01. 수집 시각을 함께 낸다. 읽은 결과는 마지막 정상 시각을 남기는 데도 쓴다"""
    parts = await health.collect(db, actor.tenant, await warn_percent(db, actor.tenant))
    await health.remember(db, actor.tenant, parts)
    record(db, actor, "health", "ADMIN_HEALTH_VIEW", audit_log.READ)
    await db.commit()
    return reply(
        {
            "collectedAt": health.iso(clock.now()),
            "components": [p.view() for p in parts],
            "tiles": tiles(parts),
            # 05.02 는 시스템관리자(와 '서비스 상태'를 허용받은 외부 지원 계정)만.
            # 01.02 운영 알림은 외부 지원 계정이 열 수 없어 링크를 그리지 않는다
            "can": {
                "detail": roles.SYSTEM in actor.roles or actor.external is not None,
                "alerts": bool(actor.roles & roles.SCREENS["/console/alerts"][1]),
            },
        }
    )


async def failed_during(
    db: DB, tenant: str, start: datetime | None, end: datetime | None
) -> int:
    """장애 중(시작 ~ 복귀)에 만들어진 작업 중 지금 실패로 남은 것"""
    if start is None or end is None:
        return 0
    failures = await store.open_failures(db, tenant)
    ids = [r.job.id for r in failures]
    if not ids:
        return 0
    count = await db.scalar(
        select(func.count())
        .select_from(ProcessingJob)
        .where(
            ProcessingJob.id.in_(ids),
            ProcessingJob.created_at >= start,
            ProcessingJob.created_at <= end,
        )
    )
    return int(count or 0)


async def detail(db: DB, tenant: str, part: health.Component) -> dict[str, Any]:
    mark = await health.mark(db, tenant, part.id)
    qa_on = await policy.qa_allowed(db)
    recovered = None
    if part.status == health.OK and mark is not None and mark.recovered_at:
        recovered = {
            "at": health.iso(mark.recovered_at),
            "failedJobs": await failed_during(
                db, tenant, mark.recovered_from, mark.recovered_at
            ),
        }
    return {
        **part.view(),
        "currentStatus": part.status,
        "lastHealthyAt": health.iso(mark.last_ok_at) if mark else None,
        "downSince": health.iso(mark.down_since) if mark else None,
        "checks": [c.view() for c in part.checks],
        "impact": health.impact(part, qa_on),
        "recheckRunning": health.running(tenant, part.id),
        "recovered": recovered,
    }


@router.get("/{component}")
async def component_view(component: str, actor: Detail, db: DB) -> JSONResponse:
    """05.02. 마지막 정상과 지금 상태를 나눠 낸다(TEST-ADM-HL-02)"""
    if not health.is_known(component):
        raise not_found()
    parts = await health.collect(db, actor.tenant, await warn_percent(db, actor.tenant))
    await health.remember(db, actor.tenant, parts)
    part = next(p for p in parts if p.id == component)
    view = await detail(db, actor.tenant, part)
    record(
        db, actor, "health", "ADMIN_HEALTH_VIEW", audit_log.READ, component=component
    )
    await db.commit()
    return reply(view)


@router.post("/{component}/recheck")
async def recheck(
    component: str, body: RecheckIn, actor: Admin, db: DB
) -> JSONResponse:
    """⑧ [다시 확인]: 즉시 점검 1회. 진행 중이면 409(연타는 1건만)"""
    if not health.is_known(component):
        raise not_found()
    record(
        db,
        actor,
        "health",
        "HEALTH_RECHECK",
        audit_log.READ,
        component=component,
        requestId=str(body.requestId),
    )
    try:
        part = await health.recheck(
            db, actor.tenant, component, await warn_percent(db, actor.tenant)
        )
    except health.Busy:
        await db.commit()
        raise AppException(
            "RECHECK_IN_PROGRESS", "이미 다시 확인하는 중입니다.", 409
        ) from None
    record(
        db,
        actor,
        "health",
        "HEALTH_CHECK_RUN",
        audit_log.READ,
        component=component,
        status=part.status,
        errorCode=part.error_code,
    )
    view = await detail(db, actor.tenant, part)
    await db.commit()
    return reply(view)
