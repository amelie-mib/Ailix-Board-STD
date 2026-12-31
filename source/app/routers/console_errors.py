"""ADM 04.05 오류 기록(API-ADM-ERR-01 · 02)

화면 번호, 오류 코드, 관련 작업 번호, 건수와 시각만 내려 준다. 문서 내용, 질문 문장,
파일명, 환자 정보는 저장하지도 내려 주지도 않는다(TEST-ADM-ERR-02).
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import ErrorRecord
from app.routers.console_accounts import DB, record, reply
from app.routers.console_jobs import cursor_of, offset_of, period_days
from app.services import audit_log, solution_status
from app.services.console import errors as store
from app.services.console import jobs, roles

router = APIRouter(prefix="/api/v1/console/errors", tags=["console-errors"])
Viewer = Annotated[ConsoleActor, Depends(require_roles(roles.OPERATOR, roles.SYSTEM))]
PAGE = 50
Kind = Literal[
    "ALL",
    "SOURCE_OPEN_ERROR",
    "CHAT_SUSPENDED",
    "PROCESS_FAILED",
    "UPLOAD_ERROR",
    "LIST_LOAD_FAILED",
    "AUTH_SERVER_ERROR",
    "DOC_OPEN_ERROR",
    "CHAT_SEARCH_FAILED",
    "PASSWORD_CHANGE_ERROR",
    "SUMMARY_MISSING",
]
# 오류 종류마다 상세 패널에 보일 관련 서비스(05.01 항목) [제안]
SERVICES: dict[str, tuple[str, ...]] = {
    store.PROCESS_FAILED: ("ENGINE", "WORKER"),
    store.SUMMARY_MISSING: ("ENGINE", "WORKER"),
    store.SOURCE_OPEN_ERROR: ("ENGINE", "STORAGE"),
    store.DOC_OPEN_ERROR: ("STORAGE", "DATABASE"),
    store.CHAT_SUSPENDED: ("ENGINE",),
    store.CHAT_SEARCH_FAILED: ("ENGINE",),
    store.UPLOAD_ERROR: ("STORAGE", "DATABASE"),
    store.LIST_LOAD_FAILED: ("DATABASE",),
    store.AUTH_SERVER_ERROR: ("DATABASE",),
    store.PASSWORD_CHANGE_ERROR: ("DATABASE",),
}
OK, ISSUE, UNKNOWN = "OK", "ISSUE", "UNKNOWN"


def not_found() -> AppException:
    return AppException("ERROR_NOT_FOUND", "오류 기록을 찾을 수 없습니다.", 404)


def iso(at: datetime | None) -> str | None:
    return jobs.iso(store.aware(at)) if at else None


def summarize(group: list[ErrorRecord]) -> dict[str, Any]:
    """같은 원인 한 줄. 번호는 처음 발생 기준, 시각은 마지막 발생"""
    group.sort(key=lambda r: store.aware(r.at))
    first, last = group[0], group[-1]
    incident = next((r.incident_ref for r in group if r.incident_ref), None)
    return {
        "errorRef": first.group_ref,
        "at": iso(last.at),
        "firstAt": iso(first.at),
        "kind": first.kind,
        "screenId": first.screen_id,
        "code": first.code,
        "jobRef": jobs.label(first.job_seq) if first.job_seq else None,
        "repeatCount": len(group),
        "incidentRef": incident,
        "state": store.LINKED
        if incident
        else store.REPEATED
        if len(group) > 1
        else store.NEW,
    }


async def groups_of(db: DB, tenant: str, refs: set[str]) -> list[dict[str, Any]]:
    if not refs:
        return []
    rows = list(
        await db.scalars(
            select(ErrorRecord).where(
                ErrorRecord.tenant == tenant, ErrorRecord.group_ref.in_(refs)
            )
        )
    )
    grouped: dict[str, list[ErrorRecord]] = {}
    for row in rows:
        grouped.setdefault(row.group_ref, []).append(row)
    # ⑦ 최신 발생 순. 초 단위 문자열이 아니라 저장된 시각으로 가른다
    latest = sorted(
        grouped.values(),
        key=lambda g: max(store.aware(r.at) for r in g),
        reverse=True,
    )
    return [summarize(g) for g in latest]


async def find(db: DB, tenant: str, ref: str) -> ErrorRecord | None:
    """문의번호(정확히 일치). 같은 원인의 뒤 번호로 찾아도 그 줄이 열린다"""
    upper = ref.strip().upper()
    if not store.REF.match(upper):
        return None
    found: ErrorRecord | None = await db.scalar(
        select(ErrorRecord).where(
            ErrorRecord.tenant == tenant, ErrorRecord.error_ref == upper
        )
    )
    return found


@router.get("")
async def error_list(
    actor: Viewer,
    db: DB,
    ref: Annotated[str | None, Query(max_length=40)] = None,
    kind: Kind = "ALL",
    date_from: Annotated[date | None, Query(alias="dateFrom")] = None,
    date_to: Annotated[date | None, Query(alias="dateTo")] = None,
    cursor: str | None = None,
) -> JSONResponse:
    """API-ADM-ERR-01. 문의번호로 찾으면 기간과 상관없이 그 줄 하나"""
    tenant = actor.tenant
    offset = offset_of(cursor)
    text = (ref or "").strip()
    matched = None
    if text:
        found = await find(db, tenant, text)
        refs = {found.group_ref} if found else set()
        matched = found.error_ref if found else None
    else:
        start, end = period_days(date_from, date_to)
        refs = set(
            await db.scalars(
                select(ErrorRecord.group_ref).where(
                    ErrorRecord.tenant == tenant,
                    ErrorRecord.at >= start,
                    ErrorRecord.at < end,
                )
            )
        )
    rows = await groups_of(db, tenant, refs)
    counts: dict[str, int] = {"ALL": len(rows)}
    for name in store.KINDS:
        counts[name] = sum(1 for r in rows if r["kind"] == name)
    shown = rows if kind == "ALL" else [r for r in rows if r["kind"] == kind]
    page = shown[offset : offset + PAGE]
    more = offset + PAGE < len(shown)
    record(
        db,
        actor,
        "errors",
        "ERROR_LOG_VIEWED",
        audit_log.READ,
        kind=kind,
        searched=bool(text),
        count=len(shown),
    )
    await db.commit()
    return reply(
        {
            "counts": counts,
            "items": page,
            "matchedRef": matched,
            "nextCursor": cursor_of(offset + PAGE) if more else None,
        }
    )


async def services(kind: str) -> list[dict[str, str]]:
    """관련 서비스 상태. 모르면 '확인 불가'로 두고 정상으로 그리지 않는다"""
    out = []
    for name in SERVICES.get(kind, ()):
        status = UNKNOWN
        if name == "ENGINE":
            probe = solution_status.recent_engine_probe()
            if probe is not None:
                status = OK if probe.result == "ok" else ISSUE
        elif name == "WORKER":
            healthy, age = solution_status.worker_state()
            if age is not None:
                status = OK if healthy else ISSUE
        elif name == "DATABASE":
            status = OK if await solution_status.database_ok() else ISSUE
        elif name == "STORAGE":
            free = solution_status.free_bytes()
            if free is not None:
                status = OK if free > solution_status.MIN_FREE_BYTES else ISSUE
        out.append({"service": name, "status": status})
    return out


@router.get("/{ref}")
async def error_detail(ref: str, actor: Viewer, db: DB) -> JSONResponse:
    """API-ADM-ERR-02. 처음과 마지막 발생, 영향받은 계정 수, 관련 서비스"""
    tenant = actor.tenant
    found = await find(db, tenant, ref)
    if found is None:
        raise not_found()
    group = list(
        await db.scalars(
            select(ErrorRecord).where(
                ErrorRecord.tenant == tenant, ErrorRecord.group_ref == found.group_ref
            )
        )
    )
    row = summarize(group)
    # ⑧-1 질문 사본 없음: 마지막 발생 기록의 원인과 원본 남음 여부(Q-302)
    last = group[-1]
    copy = (
        {
            "copyMissingReason": last.copy_missing_reason or store.NOT_FOUND,
            "originalAvailable": last.original_available,
        }
        if last.code == store.COPY_MISSING
        else {}
    )
    # 로그인 전 화면은 계정을 모르므로 발생 수만 센다
    accounts = {r.account_hash for r in group if r.account_hash}
    record(
        db,
        actor,
        "errors",
        "ERROR_LOG_VIEWED",
        audit_log.READ,
        errorRef=row["errorRef"],
    )
    await db.commit()
    return reply(
        {
            **row,
            "matchedRef": found.error_ref,
            "lastAt": row["at"],
            "affectedUsers": len(accounts),
            "preLogin": found.screen_id in store.PRELOGIN,
            "relatedServices": await services(row["kind"]),
            **copy,
        }
    )
