"""Persist a source-link problem using references to an immutable AI result."""

import hashlib
import re
from datetime import UTC
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.case_gate import opened_document
from app.models import AuditEvent
from app.models.mediup import CaseState, SummaryRevision
from app.services import audit_log
from app.services.mediup import cases, intake, status
from app.services.mediup.actor import Actor

ENTITY = "SourceLinkReport"
DOC_ID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


def case_ids_for_receipt(receipt: str) -> Select[tuple[str]]:
    return select(AuditEvent.detail["caseId"].as_string()).where(
        AuditEvent.entity == ENTITY, AuditEvent.entity_id == receipt.upper()
    )


def _receipt(row: AuditEvent) -> dict[str, Any]:
    detail = row.detail or {}
    return {
        "reportNo": row.entity_id,
        "status": "received",
        "at": (row.at if row.at.tzinfo else row.at.replace(tzinfo=UTC)).isoformat(),
        "revisionNo": detail.get("revisionNo"),
        "reasonCode": detail["reasonCode"],
    }


def _for_case(case_id: str) -> Select[tuple[AuditEvent]]:
    return select(AuditEvent).where(
        AuditEvent.entity == ENTITY, AuditEvent.detail["caseId"].as_string() == case_id
    )


async def for_case(db: AsyncSession, case_id: str) -> list[dict[str, Any]]:
    rows = await db.scalars(_for_case(case_id).order_by(AuditEvent.id.desc()))
    return [_receipt(row) for row in rows]


async def by_number(db: AsyncSession, case_id: str, receipt: str) -> dict[str, Any]:
    row = await db.scalar(_for_case(case_id).where(AuditEvent.entity_id == receipt))
    if row is None:
        raise intake.not_found()
    return _receipt(row)


async def _locked_confirmed(
    db: AsyncSession, snapshot: status.Snapshot
) -> status.Snapshot:
    case = snapshot.case
    if not await cases.lock(db, case.id, [CaseState.SEALED]):
        raise intake.not_found()
    if await cases.open_deletion_request(db, case.id):
        raise intake.deletion_requested()
    current = await status.snapshot(db, case)
    if current.identity != "confirmed":
        raise intake.CaseError(
            "IDENTITY_NOT_CONFIRMED", "mediup.api.identity_not_confirmed", 403
        )
    return current


async def report_document(
    db: AsyncSession,
    snapshot: status.Snapshot,
    actor: Actor,
    document_id: str,
) -> dict[str, Any]:
    current = await _locked_confirmed(db, snapshot)
    opened_document(current, document_id)
    case_id = current.case.public_id
    reason = "EXTRACTION_OMISSION"
    return await _store(
        db,
        actor,
        case_id,
        f"{case_id}/{document_id}/{reason}",
        {"documentId": document_id, "reasonCode": reason},
    )


async def create(
    db: AsyncSession,
    snapshot: status.Snapshot,
    actor: Actor,
    revision_no: int,
    item_id: str,
    citation_index: int,
    reason: str,
) -> dict[str, Any]:
    case = snapshot.case
    await _locked_confirmed(db, snapshot)
    revision = await db.scalar(
        select(SummaryRevision).where(
            SummaryRevision.case_id == case.id,
            SummaryRevision.revision_no == revision_no,
        )
    )
    if revision is None:
        raise intake.not_found()
    item = next(
        (
            item
            for section in revision.sections or []
            for item in section["items"]
            if item.get("itemId") == item_id
        ),
        None,
    )
    citations = item.get("citations", []) if item else []
    if citation_index >= len(citations):
        raise intake.not_found()
    # A lost response is retried against the same frozen citation and fault.
    identity = f"{case.public_id}/{revision_no}/{item_id}/{citation_index}/{reason}"
    document = citations[citation_index].get("documentId")
    detail: dict[str, Any] = {
        "revisionNo": revision_no,
        "itemId": item_id,
        "citationIndex": citation_index,
        "reasonCode": reason,
    }
    if isinstance(document, str) and DOC_ID.fullmatch(document):
        detail["documentId"] = document
    return await _store(db, actor, case.public_id, identity, detail)


async def _store(
    db: AsyncSession,
    actor: Actor,
    case_id: str,
    identity: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    number = "SRC-" + hashlib.sha256(identity.encode()).hexdigest()[:20].upper()
    row = await db.scalar(_for_case(case_id).where(AuditEvent.entity_id == number))
    if row is None:
        detail = {"event": "REPORT_CREATE", "caseId": case_id, **metadata}
        row = audit_log.record(
            db,
            audit_log.CREATE,
            number,
            actor=actor.display,
            entity=ENTITY,
            detail=detail,
        )
    await db.flush()
    result = _receipt(row)
    await db.commit()
    return result
