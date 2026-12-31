"""운영콘솔 설정 버전과 변경 이력(ADM 03.07), 설정 충돌과 적용 실패(ADM 03.06)

실제 경로는 docs/api-map.md. 03.07 은 운영 역할 모두 조회(Q-24), 복원 설정 초안 만들기는
정책관리자. 03.06 은 정책관리자. 옛 버전을 고르는 것만으로는 복원되지 않는다.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.console import HospitalPolicyVersion, HospitalSettingDraft
from app.routers.console_accounts import DB, reply
from app.routers.console_policy import finish, iso, versions, who
from app.services.console import history, policy, roles

router = APIRouter(prefix="/api/v1/console/settings", include_in_schema=False)

Reader = Annotated[ConsoleActor, Depends(require_roles(*roles.OPS_ROLES))]
PolicyEditor = Annotated[ConsoleActor, Depends(require_roles(roles.POLICY))]

STATE_ACTIVE, STATE_SUPERSEDED = "ACTIVE", "SUPERSEDED"


def areas_of(row: HospitalPolicyVersion) -> list[str]:
    found = {c["area"] for c in row.changes or []}
    return sorted(found, key=policy.AREAS.index)


async def draft_row(db: DB, tenant: str, me: str) -> dict[str, Any] | None:
    """설정 초안도 이력에 보인다(03.07 ⑦ '적용 전')"""
    drafts = await policy.authors(db, tenant)
    if not drafts:
        return None
    state = await versions(db, tenant)
    return {
        "draftId": policy.draft_label(state.draft_seq),
        "areas": sorted(drafts, key=policy.AREAS.index),
        "savedBy": sorted({d["savedName"] or "" for d in drafts.values()}),
        "mine": all(d["savedBy"] == me for d in drafts.values()),
    }


@router.get("/history")
async def list_history(actor: Reader, db: DB) -> Response:
    """API-ADM-POL-05 이력"""
    rows = await history.version_rows(db, actor.tenant)
    active = await history.active_version(db, actor.tenant)
    names = await policy.names(db, {r.applied_by for r in rows})
    return reply(
        {
            "current": policy.version_label(active),
            "currentVersion": active,
            "previous": policy.version_label(active - 1) if active > 1 else None,
            "versions": [
                {
                    "version": policy.version_label(r.version),
                    "number": r.version,
                    "areas": areas_of(r),
                    "state": STATE_ACTIVE if r.version == active else STATE_SUPERSEDED,
                    "jobState": r.state,
                    "jobId": r.job_id,
                    "appliedBy": names.get(r.applied_by, ""),
                    "appliedAt": iso(r.applied_at),
                    "restore": history.restore_state(rows, r.version, active),
                }
                for r in rows
            ],
            "draft": await draft_row(db, actor.tenant, actor.ref),
            "can": {"restore": roles.POLICY in actor.roles},
        }
    )


async def version_of(db: DB, tenant: str, number: int) -> HospitalPolicyVersion:
    row = await db.scalar(
        select(HospitalPolicyVersion).where(
            HospitalPolicyVersion.tenant == tenant,
            HospitalPolicyVersion.version == number,
        )
    )
    if row is None:
        raise AppException("NOT_FOUND", "설정 버전을 찾을 수 없습니다.", 404)
    return row


@router.get("/history/{number}")
async def version_detail(number: int, actor: Reader, db: DB) -> Response:
    """03.07 ⑧ 상세: 변경 전후 값, 사유, 승인 참조, 적용 시각, 영역별 저장한 사람"""
    row = await version_of(db, actor.tenant, number)
    refs = {row.applied_by} | {t.get("savedBy") or "" for t in row.targets or []}
    names = await policy.names(db, refs)
    return reply(
        {
            "version": policy.version_label(row.version),
            "number": row.version,
            "changes": row.changes,
            "reason": row.reason,
            "approvalRef": row.approval_ref,
            "appliedAt": iso(row.applied_at),
            "appliedBy": names.get(row.applied_by, ""),
            "jobState": row.state,
            "jobId": row.job_id,
            # 영역마다 설정 초안을 저장한 사람과 시각(Q-75 보완 ③)
            "savers": {
                t["area"]: {
                    "name": names.get(t.get("savedBy") or "", ""),
                    "at": t.get("savedAt"),
                }
                for t in row.targets or []
                if t.get("savedBy")
            },
        }
    )


@router.get("/compare")
async def compare(
    actor: Reader,
    db: DB,
    base: Annotated[int, Query(ge=0)],
    target: Annotated[int, Query(ge=0)],
    current: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    """API-ADM-POL-05 diff(base, target). 비교 중 현재 버전이 바뀌면 409"""
    active = await history.active_version(db, actor.tenant)
    if current is not None and current != active:
        raise AppException(
            "COMPARE_STALE",
            "비교하는 동안 현재 설정이 바뀌었습니다. 다시 비교해 주세요.",
            409,
            {"currentVersion": active},
        )
    if base > active or target > active:
        raise AppException("NOT_FOUND", "설정 버전을 찾을 수 없습니다.", 404)
    found = history.diff(
        await history.snapshot(db, actor.tenant, base),
        await history.snapshot(db, actor.tenant, target),
    )
    policy.audit(
        db,
        who(actor),
        actor.tenant,
        "EVT-POL-COMPARE",
        baseVersion=policy.version_label(base),
        targetVersion=policy.version_label(target),
    )
    return await finish(
        db,
        {
            "base": policy.version_label(base),
            "target": policy.version_label(target),
            "currentVersion": active,
            "changes": found,
        },
    )


class RestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fromVersion: int = Field(ge=1)
    expectedVersion: int = Field(ge=0)
    requestId: UUID


@router.post("/restore-draft")
async def restore_draft(body: RestoreIn, actor: PolicyEditor, db: DB) -> Response:
    """API-ADM-POL-02 복원 설정 초안. 적용은 03.05 검증을 거친다(TEST-ADM-POL-07)"""
    again = await db.scalar(
        select(HospitalSettingDraft).where(
            HospitalSettingDraft.tenant == actor.tenant,
            HospitalSettingDraft.request_id == str(body.requestId),
        )
    )
    state = await versions(db, actor.tenant)
    if again is None:
        if body.expectedVersion != state.active_version:
            raise policy.conflict()
        drafts = await policy.authors(db, actor.tenant)
        if drafts:
            # 적용 전 설정 초안이 있으면 복원 초안이 섞이지 않게 막는다(Q-75 보완 ④)
            raise AppException(
                "DRAFTS_PENDING",
                "적용 전 설정 초안이 있어 복원할 수 없습니다. 설정 초안을 적용하거나 "
                "정리한 뒤 다시 시도해 주세요.",
                409,
                {
                    "drafts": [
                        {
                            "area": area,
                            "savedBy": d["savedName"],
                            "savedAt": d["savedAt"],
                        }
                        for area, d in sorted(
                            drafts.items(), key=lambda kv: policy.AREAS.index(kv[0])
                        )
                    ]
                },
            )
        await version_of(db, actor.tenant, body.fromVersion)
        values = await history.restore_values(db, actor.tenant, body.fromVersion)
        if not values:
            raise AppException(
                "NOTHING_TO_RESTORE", "지금 설정과 같아 복원할 내용이 없습니다.", 422
            )
        await history.save_restore(
            db, actor.tenant, values, actor.ref, str(body.requestId)
        )
        await db.flush()
        state = await versions(db, actor.tenant)
        policy.audit(
            db,
            who(actor),
            actor.tenant,
            "EVT-POL-RESTORE-DRAFT",
            fromVersion=policy.version_label(body.fromVersion),
            draftId=policy.draft_label(state.draft_seq),
            areas=sorted(values, key=policy.AREAS.index),
            requestId=str(body.requestId),
        )
    found = await policy.changes(db, actor.tenant)
    return await finish(
        db,
        {
            "draftId": policy.draft_label(state.draft_seq),
            "areas": sorted({c["area"] for c in found}, key=policy.AREAS.index),
            "fromVersion": policy.version_label(body.fromVersion),
        },
    )


@router.get("/conflict")
async def conflict_view(
    actor: PolicyEditor,
    db: DB,
    base: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    """03.06. 겹친 항목만 보이고 자동으로 합치지 않는다(Q-75 보완 ⑤)"""
    state = await versions(db, actor.tenant)
    active = state.active_version
    authors = await policy.authors(db, actor.tenant)
    if base is None:
        bases = [a["baseVersion"] for a in authors.values() if a["baseVersion"]]
        base = min(bases) if bases else active
    found = await policy.changes(db, actor.tenant)
    conflicts, later = await history.overlap(db, actor.tenant, base, found)
    rows = await history.version_rows(db, actor.tenant)
    latest = rows[0] if rows else None
    status = "CONFLICT" if base < active else "NONE"
    if latest is not None and latest.state == policy.APPLYING:
        done = sum(1 for t in latest.targets or [] if t["state"] == "APPLIED")
        status = "PARTIAL" if done else "UNKNOWN"
    names = await policy.names(db, {r.applied_by for r in later})
    return reply(
        {
            "status": status,
            "baseVersion": policy.version_label(base),
            "currentVersion": policy.version_label(active),
            "expectedVersion": active,
            "draftId": policy.draft_label(state.draft_seq) if found else None,
            "draftAreas": sorted({c["area"] for c in found}, key=policy.AREAS.index),
            "conflicts": conflicts,
            "applied": history.applied_mine(later, actor.ref),
            "later": [
                {
                    "version": policy.version_label(r.version),
                    "areas": areas_of(r),
                    "appliedBy": names.get(r.applied_by, ""),
                    "appliedAt": iso(r.applied_at),
                }
                for r in later
            ],
            "jobId": latest.job_id
            if latest and status in ("PARTIAL", "UNKNOWN")
            else None,
        }
    )
