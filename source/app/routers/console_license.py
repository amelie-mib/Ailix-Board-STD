"""운영콘솔 라이선스와 시간 동기화 API (ADM 05.03)

API-ADM-LIC-01 · 02(가칭). 실제 경로는 docs/api-map.md. 시스템관리자 화면이다. 외부 지원
임시 계정(08.06a)은 '서비스 상태'를 허용받았으면 조회만 한다.
엔진 키 등록 화면은 없다(AI 엔진사가 등록). 제품 라이선스만 반입한 파일을 검증해
적용한다.
파일 본문은 저장하지 않고 이름 · 크기 · SHA-256 · 반입 승인 번호와 결과만 남긴다.
"""

import base64
import binascii
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.config import settings
from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import LicenseFile
from app.routers.console_accounts import DB, reply
from app.routers.console_policy import chat_enabled
from app.services import audit_log, clock
from app.services.console import intake_limit, licenses, policy, roles, sealed, setup

router = APIRouter(prefix="/api/v1/console/license", include_in_schema=False)
Reader = Annotated[
    ConsoleActor, Depends(require_roles(roles.SYSTEM, vendor_menu="HEALTH"))
]
Admin = Annotated[ConsoleActor, Depends(require_roles(roles.SYSTEM))]
ENTITY = "License"


def record(
    db: DB, actor: ConsoleActor, entity_id: str, event: str, **detail: object
) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        entity_id,
        actor=actor.login,
        entity=ENTITY,
        detail={"event": event, "tenant": actor.tenant, **detail},
        principal_ref=actor.ref,
    )


def file_view(row: LicenseFile) -> dict[str, Any]:
    return {
        "ref": licenses.label(row.seq),
        "requestId": row.request_id,
        "fileName": row.file_name,
        "size": row.size,
        "sha256": row.sha256,
        "importApprovalRef": row.approval_ref,
        "result": row.result,
        "reason": row.reason,
        "at": clock.aware(row.created_at).isoformat(),
        "by": row.created_name,
    }


async def view(db: DB, actor: ConsoleActor) -> dict[str, Any]:
    today = clock.today()
    sheet = await setup.sheet(db, actor.tenant)
    recent = list(
        await db.scalars(
            select(LicenseFile)
            .where(LicenseFile.tenant == actor.tenant)
            .order_by(LicenseFile.seq.desc())
            .limit(5)
        )
    )
    limit = await intake_limit.status(db, actor.tenant)
    return {
        "product": licenses.product_view(
            await licenses.product(db, actor.tenant), today
        ),
        "engine": licenses.engine_view(
            await licenses.engine_row(db, actor.tenant), today
        ),
        "timeSync": licenses.time_sync(),
        "certificates": licenses.certificates(sheet.certificates or [], today),
        # ⑤-1 제품 구성 값(읽기 전용). 바꾸려면 07.03 업데이트 패키지
        "install": {
            "chatEnabled": chat_enabled(),
            "engineMaxFileSizeMB": policy.engine_max_mb(),
        },
        "warnDays": {
            "license": settings.mediup_license_warn_days,
            "certificate": settings.mediup_cert_warn_days,
        },
        "limit": limit.view(),
        "licenseLimited": limit.reason == intake_limit.LICENSE_EXPIRED,
        "files": [file_view(r) for r in recent],
        "can": {"verify": actor.external is None, "recheck": actor.external is None},
    }


@router.get("")
async def status(actor: Reader, db: DB) -> JSONResponse:
    return reply(await view(db, actor))


@router.post("/recheck")
async def recheck(actor: Admin, db: DB) -> JSONResponse:
    """⑬ [상태 다시 확인]: 엔진 라이선스를 지금 조회한다. 실패해도 지금 제한은 그대로"""
    await licenses.check_engine(db, actor.tenant)
    await db.commit()
    return reply(await view(db, actor))


class VerifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requestId: UUID
    fileName: str = Field(min_length=1, max_length=200)
    size: int = Field(ge=1, le=licenses.MAX_FILE_BYTES)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    importApprovalRef: str = Field(min_length=1, max_length=64)
    # 파일 본문(base64). 서버는 검증에만 쓰고 저장하지 않는다
    content: str = Field(min_length=1, max_length=licenses.MAX_FILE_BYTES * 2)


def failed(row: LicenseFile) -> AppException:
    return AppException(
        "LICENSE_VERIFY_FAILED",
        licenses.VERIFY_FAILED_TEXT,
        422,
        {"reason": row.reason, "file": file_view(row)},
    )


@router.post("/verify")
async def verify(body: VerifyIn, actor: Admin, db: DB) -> JSONResponse:
    """⑫ [라이선스 파일 검증]. 통과하면 적용, 실패하면 적용하지 않고 감사에 남긴다.
    같은 requestId 는 같은 결과(연결이 끊겨 다시 보내도 두 번 검증하지 않는다)"""
    again = await db.scalar(
        select(LicenseFile).where(
            LicenseFile.tenant == actor.tenant,
            LicenseFile.request_id == str(body.requestId),
        )
    )
    if again is not None:
        if again.result != licenses.PASSED:
            raise failed(again)
        return reply({**await view(db, actor), "verified": file_view(again)})
    if not sealed.approval_ok(body.importApprovalRef):
        raise AppException(
            "APPROVAL_INVALID",
            sealed.APPROVAL_INVALID,
            422,
            {"field": "importApprovalRef"},
        )
    try:
        raw = base64.b64decode(body.content, validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    today = clock.today()
    checked = licenses.check_file(raw, body.size, body.sha256, today)
    seq = (
        await db.scalar(
            select(func.max(LicenseFile.seq)).where(LicenseFile.tenant == actor.tenant)
        )
        or 0
    ) + 1
    found = checked.body or {}
    row = LicenseFile(
        id=str(uuid4()),
        tenant=actor.tenant,
        seq=seq,
        request_id=str(body.requestId),
        file_name=body.fileName,
        size=body.size,
        sha256=body.sha256.lower(),
        approval_ref=body.importApprovalRef,
        result=licenses.PASSED if checked.ok else licenses.FAILED,
        reason=checked.reason,
        edition=str(found.get("edition"))[:40] if found.get("edition") else None,
        version=str(found.get("version"))[:40] if found.get("version") else None,
        features=[str(f)[:40] for f in found.get("features") or []][:20],
        issued_on=licenses.parse_date(found.get("issuedOn")),
        expires_on=licenses.parse_date(found.get("expiresOn")),
        created_by=actor.ref,
        created_name=actor.name,
        created_at=clock.now(),
    )
    db.add(row)
    await db.flush()
    common = {
        "licenseRef": licenses.label(seq),
        "fileName": row.file_name,
        "size": row.size,
        "sha256": row.sha256,
        "importApprovalRef": row.approval_ref,
        "requestId": row.request_id,
    }
    record(db, actor, row.id, "EVT-LIC-VERIFY", result=row.result, **common)
    if not checked.ok:
        record(db, actor, row.id, "EVT-LIC-VERIFY-FAILED", reason=row.reason, **common)
        await db.commit()
        raise failed(row)
    record(
        db,
        actor,
        row.id,
        "EVT-LIC-APPLY",
        expiresOn=row.expires_on.isoformat() if row.expires_on else None,
        **common,
    )
    await licenses.enforce(db, actor.tenant)
    await db.commit()
    return reply({**await view(db, actor), "verified": file_view(row)})
