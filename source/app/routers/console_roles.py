"""운영콘솔 운영 역할과 권한 범위 API (ADM 02.04). 실제 경로는 docs/api-map.md

역할 정의는 고정이다(운영 역할 5종, 추가 권한 7종). 계정관리자는 사용자에게 운영 역할과
추가 권한을 주고 회수하며 사유를 남긴다. 보안담당자는 역할 정의만 본다.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.config import settings
from app.dependencies.console import AccountManagerActor, ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.local_account import LocalAccount
from app.routers.console_accounts import (
    DB,
    Line,
    Locale,
    invalid,
    other_managers,
    owned,
    record,
    reply,
)
from app.services import audit_log
from app.services.console import accounts, roles

router = APIRouter(prefix="/api/v1/console", include_in_schema=False)
RoleReader = Annotated[
    ConsoleActor, Depends(require_roles(roles.ACCOUNTS, roles.SECURITY))
]


@router.get("/roles")
async def definitions(actor: RoleReader, db: DB) -> JSONResponse:
    """API-ADM-ROLE-01 역할 정의 조회. 역할별 메뉴는 서버의 메뉴 표 그대로"""
    await db.commit()
    return reply(
        {
            "canEdit": roles.ACCOUNTS in actor.roles,
            "roles": [
                {
                    "key": role,
                    "menus": [m["key"] for m in roles.menu_for(frozenset({role}))],
                }
                for role in roles.OPS_ROLES
            ],
            "extras": [
                {"key": key, "base": roles.EXTRA_BASE[key]} for key in roles.EXTRAS
            ],
            "conflictPairs": settings.mediup_role_conflict_pairs,
        }
    )


def user_roles(
    row: LocalAccount, actor: ConsoleActor, locale: str
) -> dict[str, object]:
    return {
        "userRef": row.subject,
        "name": row.display,
        "loginId": row.login,
        "dept": row.department,
        "service": accounts.service_text(row, locale),
        "opsRoles": [r for r in roles.OPS_ROLES if r in (row.ops_roles or [])],
        "extraPermissions": [
            e for e in roles.EXTRAS if e in (row.extra_permissions or [])
        ],
        "version": row.version,
        "self": row.subject == actor.subject,
        "dualAllowed": row.role not in roles.SERVICE_ROLES
        or actor.applied.dual_role_console,
    }


@router.get("/roles/users/{user_ref}")
async def get_user_roles(
    user_ref: str, actor: AccountManagerActor, db: DB, locale: Locale
) -> JSONResponse:
    row = await owned(db, actor.tenant, user_ref)
    body = user_roles(row, actor, locale)
    await db.commit()
    return reply(body)


class RoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opsRoles: list[str] = Field(max_length=5)
    extraPermissions: list[str] = Field(default_factory=list, max_length=7)
    reason: Annotated[Line, StringConstraints(min_length=1, max_length=200)]
    expectedVersion: int = Field(ge=1)
    requestId: UUID


@router.put("/roles/users/{user_ref}")
async def change_user_roles(
    user_ref: str,
    body: RoleChange,
    actor: AccountManagerActor,
    db: DB,
    locale: Locale,
) -> JSONResponse:
    """API-ADM-ROLE-01 사용자 역할 변경. 다음 요청부터 서버가 새 역할로 검사한다"""
    row = await owned(db, actor.tenant, user_ref)
    if row.subject == actor.subject:
        # 02.04 자기 승인 금지. 자기 계정의 역할은 다른 계정관리자가 바꾼다
        raise AppException(
            "SELF_PERMISSION_CHANGE", "자기 계정의 권한은 바꿀 수 없습니다.", 403
        )
    if row.version != body.expectedVersion:
        raise AppException(
            "VERSION_CONFLICT",
            "다른 관리자가 먼저 바꿨습니다. 최신 값을 다시 불러와 주세요.",
            409,
        )
    if set(body.opsRoles) - set(roles.OPS_ROLES):
        raise invalid("OPS_ROLE_UNKNOWN", "운영 역할을 다시 골라 주세요.", "opsRoles")
    if set(body.extraPermissions) - set(roles.EXTRAS):
        raise invalid(
            "EXTRA_UNKNOWN", "추가 권한을 다시 골라 주세요.", "extraPermissions"
        )
    before_ops = [r for r in roles.OPS_ROLES if r in (row.ops_roles or [])]
    before_extras = [e for e in roles.EXTRAS if e in (row.extra_permissions or [])]
    ops = [r for r in roles.OPS_ROLES if r in body.opsRoles]
    extras = [e for e in roles.EXTRAS if e in body.extraPermissions]
    if ops == before_ops and extras == before_extras:
        raise invalid("NO_CHANGE", "바꾼 역할이 없습니다.", "opsRoles")
    service = row.role in roles.SERVICE_ROLES
    if not service and not ops:
        raise invalid("OPS_ROLE_REQUIRED", "운영 역할을 골라 주세요.", "opsRoles")
    if service and not actor.applied.dual_role_console and set(ops) - set(before_ops):
        raise invalid(
            "DUAL_ROLE_DISABLED",
            "겸임 계정의 운영콘솔 열기를 쓰지 않는 병원입니다. "
            "운영 업무용 계정은 따로 만들어 주세요.",
            "opsRoles",
        )
    for extra in extras:
        if roles.EXTRA_BASE[extra] not in ops:
            raise invalid(
                "EXTRA_NEEDS_ROLE",
                "추가 권한은 그 권한을 쓰는 운영 역할이 있을 때만 줄 수 있습니다.",
                "extraPermissions",
            )
    if (
        roles.ACCOUNTS in before_ops
        and roles.ACCOUNTS not in ops
        and not await other_managers(db, actor.tenant, row.subject)
    ):
        raise AppException(
            "LAST_ACCOUNT_MANAGER",
            "마지막 계정관리자의 권한은 회수할 수 없습니다.",
            409,
        )
    warning = roles.conflicts(
        set(ops), set(extras), settings.mediup_role_conflict_pairs
    )
    row.ops_roles = ops
    row.extra_permissions = extras
    if service and not ops:
        row.dual_console = False
    row.version += 1
    common = {
        "opsBefore": before_ops,
        "opsAfter": ops,
        "extrasBefore": before_extras,
        "extrasAfter": extras,
        "reason": body.reason,
        "requestId": str(body.requestId),
        "conflict": warning,
    }
    for role in ops:
        if role not in before_ops:
            record(
                db,
                actor,
                row.subject,
                "ROLE_ASSIGNED",
                audit_log.UPDATE,
                role=role,
                **common,
            )
    for role in before_ops:
        if role not in ops:
            record(
                db,
                actor,
                row.subject,
                "ROLE_REVOKED",
                audit_log.UPDATE,
                role=role,
                **common,
            )
    for extra in extras:
        if extra not in before_extras:
            record(
                db,
                actor,
                row.subject,
                "EXTRA_PERMISSION_GRANTED",
                audit_log.UPDATE,
                permission=extra,
                **common,
            )
    for extra in before_extras:
        if extra not in extras:
            # 명세에 없는 이벤트. 회수도 전후 값과 사유를 남긴다(docs/open-questions.md)
            record(
                db,
                actor,
                row.subject,
                "EXTRA_PERMISSION_REVOKED",
                audit_log.UPDATE,
                permission=extra,
                **common,
            )
    body_out = {**user_roles(row, actor, locale), "warning": warning}
    await db.commit()
    return reply(body_out)
