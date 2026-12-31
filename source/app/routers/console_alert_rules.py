"""운영콘솔 운영 알림 기준 API (ADM 05.04)

API-ADM-ALERT-02(가칭) GET · PUT /api/v1/console/settings/alerts. 시스템관리자 ·
정책관리자가 보고 설정 초안으로 저장한다. 적용은 03.05(정책관리자)를 거친다. 기준 값과
받는 역할만 다루고 알림 본문은 없다.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.routers.console_accounts import DB
from app.routers.console_policy import finish, iso, store_draft, versions, who
from app.services.console import alert_rules as rules
from app.services.console import policy, roles

router = APIRouter(prefix="/api/v1/console", include_in_schema=False)

# 머리 '시스템관리자, 정책관리자'
Editor = Annotated[ConsoleActor, Depends(require_roles(roles.SYSTEM, roles.POLICY))]

RuleType = Literal[
    "STORAGE_WARN",
    "PROCESSING_DELAY",
    "ENGINE_DOWN",
    "INTAKE_FOLDER_UNREACHABLE",
    "CUTOFF_PROCESSING",
    "SUPERVISOR_ENDING",
    "FOLDER_FAILED",
]


async def view(db: DB, actor: ConsoleActor) -> dict[str, Any]:
    sec = await policy.section(db, actor.tenant, rules.AREA)
    state = await versions(db, actor.tenant)
    current = sec.draft or sec.applied
    return {
        "status": "APPLIED" if rules.is_set(rules.load(sec.applied)) else "UNSET",
        "policyVersion": policy.version_label(state.active_version),
        "applied": rules.to_rules(sec.applied),
        "rules": rules.to_rules(current),
        "edit": {
            "state": "draft" if sec.draft is not None else "applied",
            "version": sec.version,
            "draftId": policy.draft_label(state.draft_seq) if sec.draft else None,
            "savedAt": iso(sec.saved_at),
        },
        "limitPercent": rules.limit_percent(),
        "releasePercent": rules.release_percent(),
        "roles": list(roles.OPS_ROLES),
        # ⑦ 콘솔 내 표시만. ⑨ 병원 내부 연계는 병원 승인 뒤 별도 구축(v1.0 없음)
        "channels": list(rules.CHANNELS),
        "external": False,
        "can": {
            "edit": True,
            # [적용 전 확인] → 03.05 는 정책관리자만 연다. 다른 역할에는 그리지 않는다
            "apply": roles.POLICY in actor.roles,
        },
    }


@router.get("/settings/alerts")
async def get_alert_rules(actor: Editor, db: DB) -> Response:
    return await finish(db, await view(db, actor))


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: RuleType
    # 형식만 받는다. 범위는 아래 검사가 기획 문구로 거부한다
    threshold: int | None = None
    duration: int | None = None
    # 같은 원인은 알림이 열려 있는 동안 한 건. 따로 정하는 창은 없다(null 만)
    dedupWindow: None = None
    recipients: list[roles.OpsRole] = Field(max_length=5)
    channels: list[Literal["CONSOLE"]] = Field(default=["CONSOLE"], max_length=1)


class RulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: list[RuleIn] = Field(min_length=1, max_length=len(rules.TYPES))
    expectedVersion: int = Field(ge=0)
    requestId: UUID


@router.put("/settings/alerts")
async def save_alert_rules(body: RulesIn, actor: Editor, db: DB) -> Response:
    """설정 초안 저장(⑩). 적용은 03.05 를 거친다(⑪)"""
    kinds = [r.type for r in body.rules]
    if len(set(kinds)) != len(kinds):
        raise AppException(
            "RULE_DUPLICATE", rules.problem_text("RECIPIENT_REQUIRED"), 422
        )
    base = await policy.effective(db, actor.tenant, rules.AREA)
    value = rules.from_rules([r.model_dump() for r in body.rules], base)
    found = rules.problems(value)
    if found:
        first = found[0]
        raise AppException(
            first["code"],
            rules.problem_text(first["code"]),
            422,
            {"field": first["field"], "problems": found},
        )
    items = await store_draft(
        db, actor, rules.AREA, value, body.expectedVersion, body.requestId
    )
    if items is not None:
        policy.audit(
            db,
            who(actor),
            actor.tenant,
            "EVT-ALERT-RULE-CHANGE",
            stage="DRAFT",
            items=items,
            requestId=str(body.requestId),
        )
    await db.flush()
    return await finish(db, await view(db, actor))
