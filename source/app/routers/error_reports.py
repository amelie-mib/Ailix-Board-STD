"""API-CLN-ERR-REPORT 의료진 화면의 오류 기록(ADM 04.05)

의료진 화면이 문의번호를 보이는 곳에서 부른다. 서버가 번호(ERR-XXXXXXXX)를 정해
돌려주고, 같은 requestId 는 같은 번호다. 화면 번호와 오류 코드, 관련 작업 번호만 받는다.
로그인 전 화면(02.02, 02.01a 화면 A)은 인증 없이 `/api/v1/public/error-reports` 로
화면 번호와 코드만 보내고, 요청 빈도를 주소마다 제한한다.
"""

import threading
import time
from collections import defaultdict, deque
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies.caller import require_caller
from app.dependencies.mediup_access import current_clinician
from app.exceptions import AppException
from app.models.database import get_db
from app.routers.mediup_ui import require_mediup
from app.services.console import errors

router = APIRouter(dependencies=[Depends(require_mediup)], include_in_schema=False)
DB = Annotated[AsyncSession, Depends(get_db)]
Code = Annotated[str, StringConstraints(pattern=errors.CODE.pattern)]
Screen = Literal[
    "03.02a",
    "04.03",
    "04.11",
    "04.12",
    "05.07b",
    "05.04b",
    "C-08",
    "02.02",
    "02.05",
    "04.08",
    "02.01a",
]
PreLogin = Literal["02.02", "02.01a"]
JobRef = Annotated[str, StringConstraints(pattern=r"^JOB-\d{3,9}$")]
Kind = Literal[
    "UPLOAD_ERROR",
    "SUMMARY_MISSING",
    "PROCESS_FAILED",
    "SOURCE_OPEN_ERROR",
    "CHAT_SUSPENDED",
    "CHAT_SEARCH_FAILED",
    "LIST_LOAD_FAILED",
    "AUTH_SERVER_ERROR",
    "DOC_OPEN_ERROR",
    "PASSWORD_CHANGE_ERROR",
]


class Limiter:
    """요청한 쪽마다 최근 1분 요청 수. 복제본 1 전제라 프로세스 안에 둔다"""

    def __init__(self) -> None:
        self._seen: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, who: str) -> bool:
        now = time.monotonic()
        with self._lock:
            seen = self._seen[who]
            while seen and now - seen[0] > 60:
                seen.popleft()
            if len(seen) >= settings.mediup_error_report_rate_per_minute:
                return False
            seen.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()


limiter = Limiter()


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenId: Screen
    # 04.05 의료진 화면 쪽 기록의 kind(12-14 Figma). 화면 번호로 정해지는 종류와
    # 다르면 422 다(Q-165). 보내지 않으면 화면 번호로 정한다
    kind: Kind | None = None
    code: Code
    jobRef: JobRef | None = None
    requestId: UUID


class PublicReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenId: PreLogin
    kind: Kind | None = None
    code: Code
    requestId: UUID


def same_kind(screen_id: str, kind: str | None) -> None:
    if kind is not None and kind != errors.SCREEN_KIND[screen_id]:
        raise AppException(
            "KIND_MISMATCH", "화면 번호와 오류 종류가 맞지 않습니다.", 422
        )


def tenant_or_404() -> str:
    tenant = settings.mediup_console_tenant
    if not tenant:
        raise AppException("NOT_FOUND", "Not Found", 404)
    return tenant


def limited() -> AppException:
    return AppException(
        "RATE_LIMITED", "요청이 너무 많습니다. 잠시 뒤 다시 시도해 주세요.", 429
    )


@router.post("/api/v1/error-reports", dependencies=[Depends(require_caller)])
async def report_error(body: Report, request: Request, db: DB) -> JSONResponse:
    tenant = tenant_or_404()
    person = current_clinician(request)
    who = (
        person.reference
        if person
        else f"ip:{request.client.host if request.client else '-'}"
    )
    same_kind(body.screenId, body.kind)
    if not limiter.allow(who):
        raise limited()
    ref = await errors.report(
        db,
        tenant,
        screen_id=body.screenId,
        code=body.code,
        job_ref=body.jobRef,
        request_id=str(body.requestId),
        account=errors.account_hash(tenant, person.reference) if person else None,
    )
    return JSONResponse(
        {"errorRef": ref}, status_code=201, headers={"Cache-Control": "no-store"}
    )


@router.post("/api/v1/public/error-reports")
async def report_public_error(
    body: PublicReport, request: Request, db: DB
) -> JSONResponse:
    tenant = tenant_or_404()
    who = f"ip:{request.client.host if request.client else '-'}"
    same_kind(body.screenId, body.kind)
    if not limiter.allow(who):
        raise limited()
    ref = await errors.report(
        db,
        tenant,
        screen_id=body.screenId,
        code=body.code,
        job_ref=None,
        request_id=str(body.requestId),
        account=None,
    )
    return JSONResponse(
        {"errorRef": ref}, status_code=201, headers={"Cache-Control": "no-store"}
    )
