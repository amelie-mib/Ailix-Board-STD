"""06.01 기록 시간 순 보기. 확인한 환자의 실제 추출 값과 문서 위치만 쓴다."""

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import DocumentReading
from app.services.mediup import facts, fields, status


def _day(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(
            value.strip().replace(".", "-").replace("/", "-")
        ).isoformat()
    except ValueError:
        return None


async def view(db: AsyncSession, snapshot: status.Snapshot) -> dict[str, Any]:
    rows = []
    used = {
        m["documentId"]: m["readingId"]
        for m in (snapshot.latest_done.manifest if snapshot.latest_done else []) or []
        if m["included"] and m.get("readingId")
    }
    readings = (
        {
            r.public_id: r
            for r in await db.scalars(
                select(DocumentReading).where(
                    DocumentReading.public_id.in_(set(used.values()))
                )
            )
        }
        if used
        else {}
    )
    for member in snapshot.members:
        doc_id = member.slot.public_id
        reading = readings.get(used.get(doc_id, ""))
        if (
            not member.openable
            or not reading
            or reading.document_id != member.slot.document_id
        ):
            continue
        # 출처가 가리키는 PDF는 같아도 다시 읽은 값이나 좌표는 다른 판일 수 있다.
        segments = facts.segments(
            reading.values, reading.locations, member.slot.page_count or 0
        )
        raw = reading.locations or {}
        items = facts.facts(reading.public_id, doc_id, reading.values, raw)
        for fact in items:
            row = fields.fact_row(fact, raw) if fact.category in fields.COLUMNS else {}
            page = row.get("page") or next(
                (c.get("page") for c in fact.citations if c.get("page")), None
            )
            if not isinstance(page, int) or not 1 <= page <= (
                member.slot.page_count or 0
            ):
                page = None
            segment = next(
                (s for s in segments if page and s.first_page <= page <= s.last_page),
                None,
            )
            if not segment and len(segments) == 1:
                segment = segments[0]
            event_day = next(
                (
                    d
                    for key in ("event_date", "test_date", "onset_date", "date")
                    if (d := _day(fact.fields.get(key)))
                ),
                None,
            )
            written_day = _day(fact.fields.get("record_date")) or _day(
                segment.record_date if segment else None
            )
            rows.append(
                {
                    "factId": fact.fact_id,
                    "documentId": doc_id,
                    "documentType": segment.document_type if segment else None,
                    "page": page,
                    "date": event_day or written_day,
                    "dateKind": "event"
                    if event_day
                    else "written"
                    if written_day
                    else "unknown",
                    "text": fact.text,
                    "testName": row.get("name") if fact.category == "results" else None,
                    "value": row.get("value"),
                    "unit": row.get("unit"),
                }
            )
    rows.sort(key=lambda row: row["date"] or "", reverse=True)
    return {"items": rows}
