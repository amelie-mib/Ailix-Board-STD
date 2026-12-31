"""의료진 03.02b ⑪ 인입 규칙 위반 조회(12-14 PO 지시 4번)

문서접수 계정만, 같은 병원의 자동 인입을 쓰는 병원만 연다. 범위는 03.02b 목록과
같다: 문서접수 계정의 부서가 담당하는 받는 곳. 폴더 위치는 진료과/담당의 폴더까지,
환자 폴더 이름과 파일명은 없다. 화면은 의료진 쪽이 만든다(경로는 docs/api-map.md).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppException
from app.models.database import get_db
from app.models.local_account import LocalAccount
from app.routers.clinician_cases import intake_viewer
from app.routers.mediup_ui import require_mediup
from app.services.console import accounts, violations
from app.services.console import intake as console_intake
from app.services.console import jobs as store

router = APIRouter(
    prefix="/api/v1/clinician/intake",
    tags=["의료진 접수 건"],
    dependencies=[Depends(require_mediup)],
)
DB = Annotated[AsyncSession, Depends(get_db)]
NO_STORE = {"Cache-Control": "private, no-store"}


def auto_off() -> AppException:
    return AppException(
        "AUTO_INTAKE_OFF", "자동 인입을 쓰지 않는 병원에는 이 목록이 없습니다.", 403
    )


@router.get("/violations")
async def intake_violations(request: Request, db: DB) -> JSONResponse:
    """API-CLN-INTAKE-VIOL(가칭). 미해결 위반 묶음, 새것부터"""
    found = await intake_viewer(request, db)
    row = found.row
    config = await console_intake.applied(db, row.tenant)
    if not config.auto:
        raise auto_off()
    mine = {s.ref for s in config.sources if row.department in s.dept_refs}
    groups = await violations.open_groups(db, row.tenant, sources=mine)
    people = {
        accounts.reference(p): p.display
        for p in await db.scalars(
            select(LocalAccount).where(LocalAccount.tenant == row.tenant)
        )
    }
    names = {s.ref: s.name for s in config.sources}
    items = [
        {
            "violationRef": g.ref,
            "sourceName": names.get(g.source_ref),
            "folderPath": g.folder,
            "fileCount": g.file_count,
            "clinicianName": people.get(g.owner_ref or ""),
            "savedAt": store.iso(g.saved_at),
            "violationReason": g.reason,
            "threshold": g.threshold(),
        }
        for g in groups
    ]
    return JSONResponse({"items": items, "count": len(items)}, headers=NO_STORE)
