"""07.04 접수별 결과 이력. 사용 행에는 본문을 싣지 않는다."""

from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.mediup import (
    Approval,
    Case,
    CaseUsageEvent,
    ReviewDraft,
    RevisionStatus,
)
from app.services.mediup import approvals, compose, features, scope, status
from app.services.mediup.intake import not_found
from app.services.mediup.review import fold


async def entries(db: AsyncSession, case: Case) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for rev in await status.revisions(db, case.id):
        rows.append(
            {
                "kind": "ai",
                "at": scope.iso(rev.finished_at or rev.created_at),
                "by": rev.requested_by_display,
                "revisionNo": rev.revision_no,
                "trigger": rev.trigger,
                "available": rev.status == RevisionStatus.DONE,
                "state": rev.status,
                "form": rev.schema_version,
                "composer": rev.composer,
                "documents": sum(1 for m in rev.manifest or [] if m["included"]),
            }
        )
    if features.enabled(features.Feature.APPROVAL):
        drafts = {
            d.public_id: d
            for d in await db.scalars(
                select(ReviewDraft).where(ReviewDraft.case_id == case.id)
            )
        }
        signed = {a.public_id: a for a in await approvals.approvals(db, case.id)}
        events = await db.scalars(
            select(AuditEvent)
            .where(
                or_(
                    and_(
                        AuditEvent.entity == approvals.REVIEW_ENTITY,
                        AuditEvent.entity_id.in_(
                            select(ReviewDraft.public_id).where(
                                ReviewDraft.case_id == case.id
                            )
                        ),
                    ),
                    and_(
                        AuditEvent.entity == approvals.APPROVAL_ENTITY,
                        AuditEvent.entity_id.in_(
                            select(Approval.public_id).where(
                                Approval.case_id == case.id
                            )
                        ),
                    ),
                )
            )
            .order_by(AuditEvent.id)
        )
        for event in events:
            detail = event.detail or {}
            kind = detail.get("operation")
            if kind not in {
                "open",
                "save",
                "abandon",
                "approve",
                "retract",
                "copy_text",
            }:
                continue
            draft = drafts.get(event.entity_id)
            signed_item = signed.get(event.entity_id)
            entry = {
                "kind": kind,
                "at": scope.iso(event.at),
                "by": event.actor,
                "available": kind in {"open", "save", "approve"},
            }
            if draft:
                entry.update(draftNo=draft.draft_no, version=detail.get("revision", 0))
            if signed_item:
                entry.update(
                    seq=signed_item.seq,
                    documents=(signed_item.header.get("scope") or {}).get("included"),
                )
            rows.append(entry)
        # copy_text는 본문 전달이다. 클립보드 성공·실패는 화면에서 따로 온다.
        by_seq = {str(approval.seq): approval.seq for approval in signed.values()}
        usage_kinds = {
            "COPY": "copied",
            "COPY_MANUAL_SELECT": "manual_copy",
            "COPY_FAILED": "failed_copy",
        }
        if by_seq:
            for usage in await db.scalars(
                select(CaseUsageEvent)
                .where(
                    CaseUsageEvent.case_id == case.id,
                    CaseUsageEvent.screen.in_(["08.04", "08.04a"]),
                    CaseUsageEvent.phase == "ACTION",
                    CaseUsageEvent.action.in_(list(usage_kinds)),
                    CaseUsageEvent.ref.in_(list(by_seq)),
                )
                .order_by(CaseUsageEvent.id)
            ):
                if usage.action in usage_kinds and usage.ref in by_seq:
                    rows.append(
                        {
                            "kind": usage_kinds[usage.action],
                            "at": scope.iso(usage.at),
                            "seq": by_seq[usage.ref],
                            "by": None,
                            "available": False,
                        }
                    )
    return sorted(rows, key=lambda row: row["at"] or "", reverse=True)


async def draft_at(
    db: AsyncSession, case: Case, number: int, version: int
) -> dict[str, Any]:
    draft = await db.scalar(
        select(ReviewDraft).where(
            ReviewDraft.case_id == case.id, ReviewDraft.draft_no == number
        )
    )
    if draft is None or not 0 <= version <= draft.revision:
        raise not_found()
    count = 0
    if version:
        saves = await db.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.entity == approvals.REVIEW_ENTITY,
                AuditEvent.entity_id == draft.public_id,
            )
            .order_by(AuditEvent.id)
        )
        expected = 1
        for event in saves:
            detail = event.detail or {}
            if detail.get("operation") != "save":
                continue
            if (
                detail.get("revision") != expected
                or not isinstance(detail.get("ops"), int)
                or detail["ops"] < 1
            ):
                raise not_found()
            count += detail["ops"]
            if expected == version:
                break
            expected += 1
        else:
            raise not_found()
        if count > len(draft.ops):
            raise not_found()
    base = await approvals.base_of(db, draft)
    return {
        "draftNo": number,
        "version": version,
        "revisionNo": base.revision.revision_no,
        "sections": compose.present(fold(base.sections, draft.ops[:count])),
    }
