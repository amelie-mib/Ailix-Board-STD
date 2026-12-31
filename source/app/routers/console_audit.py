"""운영콘솔 감사 기록 API (ADM 06.01 · 06.02 · 06.02a)

API-ADM-AUDIT-01(가칭) 조회, API-ADM-AUDIT-02(가칭) 내보내기 요청,
API-ADM-AUDIT-STATUS · DOWNLOAD(가칭). 실제 경로는 docs/api-map.md.
보안담당자만 연다. 내보내기와 다운로드는 추가 권한 '감사 내보내기'가 있어야 하고,
다운로드는 요청할 때마다 세션, 역할, 추가 권한, 만료를 다시 확인한다. 원장 본문,
환자 정보, 비밀값은 내보내지 않는다. 파일은 AES-256 암호 ZIP 이고 비밀번호는 그
응답에서 한 번만 보인다(Q-210, app/services/console/sealed.py).
"""

import csv
import io
import re
from datetime import date, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.config import settings
from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.audit_events import AuditEvent
from app.models.console import AuditExport
from app.models.local_account import LocalAccount
from app.routers.console_accounts import DB, record, reply
from app.services import audit_log, clock
from app.services.console import audit_trail as trail
from app.services.console import licenses, policy, roles, sealed

router = APIRouter(prefix="/api/v1/console/audit", include_in_schema=False)
Security = Annotated[ConsoleActor, Depends(require_roles(roles.SECURITY))]
# 다운로드는 권한을 잃은 사람의 요청도 받아
# 거부 기록(EVT-EXPORT-DOWNLOAD-DENIED)을 남긴다
AnyOps = Annotated[ConsoleActor, Depends(require_roles(*roles.OPS_ROLES))]

FIELDS = ("actor", "at", "ref", "action", "result")
FIELD_TITLES = ("행위자", "시각", "참조번호", "행위", "결과")
RESULT_TITLES = {trail.SUCCESS: "성공", trail.FAILED: "실패", trail.DENIED: "거부"}
QUEUED, RUNNING, READY, FAILED, EXPIRED = (
    "QUEUED",
    "RUNNING",
    "READY",
    "FAILED",
    "EXPIRED",
)
NO_EXPORT = "감사 내보내기 권한이 없습니다."
NO_DOWNLOAD = "다운로드 권한이 없어 파일을 열 수 없습니다."
GONE = "다운로드 기간이 지났습니다. 새로 요청해 주세요."
Group = Literal[
    "ACCOUNT_SECURITY",
    "LOGIN",
    "DENIED",
    "INTAKE_LIMIT",
    "SOURCE_OPEN",
    "CASE_OPEN",
    "COPY",
    "PRINT_EXPORT",
    "PERMISSION",
    "SETTINGS",
    "SCREEN_SWITCH",
    "SUPPORT_ACCESS",
    "PATIENT_CHECK",
    "INTAKE_VIOLATION",
    "ASSIGNMENT",
    "DRAFT_EDIT",
    "APPROVAL",
    "REPROCESS",
    "QUESTION",
    "FOLDER",
    "INTAKE",
    "RETENTION",
    "DELETION",
    "JOBS",
]
Result = Literal["SUCCESS", "FAILED", "DENIED"]
Period = Literal["7d", "30d", "90d", "custom"]
SearchText = Annotated[str, Field(max_length=64, pattern=r"^[^\x00-\x1f\x7f]*$")]


async def extras(db: DB, actor: ConsoleActor) -> set[str]:
    found = await db.scalar(
        select(LocalAccount.extra_permissions).where(
            LocalAccount.tenant == actor.tenant, LocalAccount.subject == actor.subject
        )
    )
    return set(found or [])


def bad_period() -> AppException:
    return AppException(
        "INVALID_PERIOD", "오늘까지 최대 90일의 기간을 선택해 주세요.", 422
    )


def query_of(
    period: str | None,
    start: date | None,
    end: date | None,
    group: str | None,
    result: str | None,
    q: str | None,
    max_id: int | None = None,
) -> trail.Query:
    try:
        first, last = trail.period(None if period == "custom" else period, start, end)
    except trail.PeriodError:
        raise bad_period() from None
    return trail.Query(first, last, group, result, (q or "").strip() or None, max_id)


def conditions(query: trail.Query) -> dict[str, Any]:
    """감사에는 조회 조건만 남긴다. 검색어는 쓴 여부만(이름일 수 있음)"""
    return {
        "start": query.start.isoformat(),
        "end": query.end.isoformat(),
        "groupFilter": query.group,
        "resultFilter": query.result,
        "searched": bool(query.q),
    }


@router.get("")
async def search(
    actor: Security,
    db: DB,
    period: Period | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    group: Group | None = None,
    result: Result | None = None,
    q: SearchText | None = None,
    before: Annotated[str | None, Query(max_length=20)] = None,
) -> JSONResponse:
    """06.01 목록(최신 먼저 50건). 감사 조회도 기록한다(AUDIT_VIEWED)"""
    query = query_of(period or "7d", start, end, group, result, q)
    cursor = trail.parse_ref(before) if before else None
    if before and cursor is None:
        raise AppException("INVALID_CURSOR", "조회 위치를 확인할 수 없습니다.", 422)
    known = await trail.people(db, actor.tenant)
    found = await trail.rows(db, actor.tenant, query, known, before=cursor)
    page = found[: trail.PAGE]
    numbers = await trail.case_numbers(db, actor.tenant, page)
    items = [trail.view(r, actor.tenant, known, numbers=numbers) for r in page]
    allowed = trail.can_export(actor.roles, await extras(db, actor))
    record(db, actor, "audit", "AUDIT_VIEWED", audit_log.READ, **conditions(query))
    await db.commit()
    return reply(
        {
            "items": items,
            "next": items[-1]["ref"] if len(found) > trail.PAGE else None,
            "start": query.start.isoformat(),
            "end": query.end.isoformat(),
            "groups": list(trail.GROUP_NAMES),
            "observedAt": trail.now_iso(),
            # 시계 불일치(05.03 연계): 서버 시간 기준 표시, 차이 경고. 값을 받지
            # 못하면 경고하지 않는다
            "clockMismatch": licenses.clock_mismatch(),
            "can": {"export": allowed},
        }
    )


@router.get("/events/{ref}")
async def event_detail(ref: str, actor: Security, db: DB) -> JSONResponse:
    """⑨ 상세 패널: 대상 참조, requestId, 접속 위치, 바뀐 항목 이름"""
    row_id = trail.parse_ref(ref)
    row = await db.get(AuditEvent, row_id) if row_id is not None else None
    if row is None:
        raise AppException(
            "AUDIT_EVENT_NOT_FOUND", "감사 기록을 찾을 수 없습니다.", 404
        )
    known = await trail.people(db, actor.tenant)
    numbers = await trail.case_numbers(db, actor.tenant, [row])
    item = trail.view(row, actor.tenant, known, full=True, numbers=numbers)
    record(db, actor, "audit", "AUDIT_VIEWED", audit_log.READ, ref=item["ref"])
    await db.commit()
    return reply(item)


# ---------------------------------------------------------------- 06.02


class QueryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: Period = "7d"
    start: date | None = Field(default=None, alias="from")
    end: date | None = Field(default=None, alias="to")
    group: Group | None = None
    result: Result | None = None
    q: SearchText | None = None


class ExportIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    query: QueryIn
    # 공백만 넣으면 아래에서 '업무 목적을 입력해 주세요.'
    purpose: str = Field(max_length=200)
    approvalRef: str | None = Field(default=None, max_length=64)
    requestId: UUID


def label(seq: int) -> str:
    return f"EXP-{seq:03d}"


def state_of(job: AuditExport) -> str:
    if (
        job.status == READY
        and job.expires_at
        and clock.now() >= clock.aware(job.expires_at)
    ):
        return EXPIRED
    return job.status


def job_view(job: AuditExport, can_download: bool) -> dict[str, Any]:
    query = trail.Query.load(job.query)
    state = state_of(job)
    return {
        "exportJobId": label(job.seq),
        "state": state,
        "snapshotId": f"S-{job.seq:03d}",
        "policyVersion": policy.version_label(job.policy_version or 0),
        "approvalRef": job.approval_ref,
        "purpose": job.purpose,
        "start": query.start.isoformat(),
        "end": query.end.isoformat(),
        "group": query.group,
        "result": query.result,
        "fields": list(FIELDS),
        "rowCount": job.row_count,
        "createdAt": clock.aware(job.created_at).isoformat(timespec="seconds"),
        "expiresAt": clock.aware(job.expires_at).isoformat(timespec="seconds")
        if job.expires_at
        else None,
        "failureCode": job.failure_code,
        "can": {"download": can_download and state == READY},
    }


@router.get("/exports/new")
async def export_form(actor: Security, db: DB) -> JSONResponse:
    """06.02 입력 전: 권한, 포함 필드, 승인 번호가 늘 필요한지"""
    return reply(
        {
            "can": {"export": trail.can_export(actor.roles, await extras(db, actor))},
            "fields": list(FIELDS),
            "approvalRequired": settings.mediup_audit_export_approval_required,
            "maxRows": settings.mediup_audit_export_max_rows,
        }
    )


def denied(
    db: DB, actor: ConsoleActor, event: str, reason: str, **detail: object
) -> None:
    record(db, actor, "audit-export", event, audit_log.READ, reason=reason, **detail)


@router.post("/exports")
async def request_export(body: ExportIn, actor: Security, db: DB) -> JSONResponse:
    """⑧ [내보내기 요청]: 권한, 목적, 승인 참조, 대상 건수를 확인하고 스냅숏을 고정"""
    if not trail.can_export(actor.roles, await extras(db, actor)):
        denied(db, actor, "EVT-EXPORT-REQUEST", "FORBIDDEN", result="DENIED")
        await db.commit()
        raise AppException("AUDIT_EXPORT_FORBIDDEN", NO_EXPORT, 403)
    found = await db.scalar(
        select(AuditExport).where(
            AuditExport.tenant == actor.tenant,
            AuditExport.request_id == str(body.requestId),
        )
    )
    if found is not None:
        # 같은 요청을 다시 받았으면 처음 작업을 돌려준다
        return reply(job_view(found, True))
    purpose = body.purpose.strip()
    if not purpose or not purpose.isprintable():
        raise AppException("PURPOSE_REQUIRED", "업무 목적을 입력해 주세요.", 422)
    approval = (body.approvalRef or "").strip() or None
    # 병원 승인 시스템 조회는 v1.0 에 없다. 입력 여부와 형식만 본다(Q-212)
    if approval is None and settings.mediup_audit_export_approval_required:
        raise AppException("APPROVAL_REF_REQUIRED", sealed.APPROVAL_REQUIRED, 422)
    if approval is not None and not sealed.approval_ok(approval):
        raise AppException("APPROVAL_REF_INVALID", sealed.APPROVAL_INVALID, 422)
    q = body.query
    snapshot = int(await db.scalar(select(func.max(AuditEvent.id))) or 0)
    query = query_of(q.period, q.start, q.end, q.group, q.result, q.q, snapshot)
    known = await trail.people(db, actor.tenant)
    limit = settings.mediup_audit_export_max_rows
    rows = await trail.rows(db, actor.tenant, query, known, limit=limit)
    if len(rows) > limit:
        denied(
            db,
            actor,
            "EVT-EXPORT-REQUEST",
            "TOO_MANY",
            result="REJECTED",
            **conditions(query),
        )
        await db.commit()
        raise AppException(
            "EXPORT_TOO_LARGE",
            "내보낼 기록이 너무 많습니다. 기간이나 조건을 줄여 다시 요청해 주세요.",
            422,
        )
    seq = (
        await db.scalar(
            select(func.max(AuditExport.seq)).where(AuditExport.tenant == actor.tenant)
        )
        or 0
    ) + 1
    now = clock.now()
    state = await policy.state(db, actor.tenant)
    job = AuditExport(
        id=str(uuid4()),
        tenant=actor.tenant,
        seq=seq,
        request_id=str(body.requestId),
        requested_by=actor.ref,
        purpose=purpose,
        approval_ref=approval,
        query=query.dump(),
        row_count=len(rows),
        policy_version=state.active_version,
        # 파일은 스냅숏으로 내려받을 때 만든다. 요청이 받아들여지면 바로 준비
        status=READY,
        created_at=now,
        ready_at=now,
        expires_at=now + timedelta(hours=settings.mediup_audit_export_hours),
    )
    db.add(job)
    record(
        db,
        actor,
        "audit-export",
        "EVT-EXPORT-REQUEST",
        audit_log.CREATE,
        exportRef=label(seq),
        purpose=purpose,
        approvalRef=approval,
        count=len(rows),
        result="ACCEPTED",
        **conditions(query),
    )
    ready = label(seq)
    record(
        db, actor, "audit-export", "EVT-EXPORT-READY", audit_log.CREATE, exportRef=ready
    )
    await db.commit()
    return reply(job_view(job, True))


def parse_label(ref: str) -> int | None:
    match = re.fullmatch(r"EXP-(\d{1,9})", ref.strip().upper())
    return int(match.group(1)) if match else None


async def own_job(db: DB, actor: ConsoleActor, ref: str) -> AuditExport | None:
    """요청한 사람의 작업만 연다(다른 보안담당자의 파일은 없는 것으로)"""
    seq = parse_label(ref)
    if seq is None:
        return None
    job = await db.scalar(
        select(AuditExport).where(
            AuditExport.tenant == actor.tenant, AuditExport.seq == seq
        )
    )
    if job is None or job.requested_by != actor.ref:
        return None
    return job


def missing() -> AppException:
    return AppException("EXPORT_NOT_FOUND", "내보내기 작업을 찾을 수 없습니다.", 404)


@router.get("/exports/{ref}")
async def export_status(ref: str, actor: Security, db: DB) -> JSONResponse:
    """API-ADM-AUDIT-STATUS: 상태, 스냅숏, 정책 버전, 만료"""
    job = await own_job(db, actor, ref)
    if job is None:
        raise missing()
    allowed = trail.can_export(actor.roles, await extras(db, actor))
    return reply(job_view(job, allowed))


class DownloadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID


@router.post("/exports/{ref}/file")
async def export_file(
    ref: str, body: DownloadIn, actor: AnyOps, db: DB
) -> JSONResponse:
    """API-ADM-AUDIT-DOWNLOAD: 내려받을 때마다 권한과 만료를 다시 확인한다

    누를 때마다 스냅숏으로 CSV 를 만들어 새 비밀번호로 암호 ZIP 에 담는다. 응답 본문에
    파일(base64), 비밀번호, 확인값을 한 번 싣고 서버에는 남기지 않는다.
    """
    allowed = trail.can_export(actor.roles, await extras(db, actor))
    if not allowed:
        denied(db, actor, "EVT-EXPORT-DOWNLOAD-DENIED", "FORBIDDEN", exportRef=ref[:20])
        await db.commit()
        raise AppException("EXPORT_DOWNLOAD_FORBIDDEN", NO_DOWNLOAD, 403)
    job = await own_job(db, actor, ref)
    if job is None:
        raise missing()
    if state_of(job) == EXPIRED:
        denied(
            db, actor, "EVT-EXPORT-DOWNLOAD-DENIED", "EXPIRED", exportRef=label(job.seq)
        )
        await db.commit()
        raise AppException("EXPORT_EXPIRED", GONE, 410)
    if state_of(job) != READY:
        raise AppException("EXPORT_NOT_READY", "파일이 아직 준비되지 않았습니다.", 409)
    query = trail.Query.load(job.query)
    known = await trail.people(db, actor.tenant)
    rows = await trail.rows(db, actor.tenant, query, known, limit=None)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(FIELD_TITLES)
    for row in rows:
        item = trail.view(row, actor.tenant, known)
        who = item["actor"] or "시스템"
        if item["org"]:
            who = f"{who}({item['org']})"
        writer.writerow(
            (
                who,
                item["at"],
                item["ref"],
                item["action"],
                RESULT_TITLES[item["result"]],
            )
        )
    stem = f"audit_{label(job.seq)}_{query.start:%Y%m%d}_{query.end:%Y%m%d}"
    file = sealed.seal(
        f"{stem}.zip", f"{stem}.csv", ("\ufeff" + out.getvalue()).encode("utf-8")
    )
    job.downloads += 1
    # 비밀번호는 남기지 않는다. 확인값은 파일 대조용이라 남긴다
    record(
        db,
        actor,
        "audit-export",
        "EVT-EXPORT-DOWNLOAD",
        audit_log.READ,
        exportRef=label(job.seq),
        count=len(rows),
        requestId=str(body.requestId),
        sha256=file.sha256,
        encryption="AES-256",
    )
    await db.commit()
    return reply(file.view())
