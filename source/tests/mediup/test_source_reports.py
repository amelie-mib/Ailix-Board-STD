from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import AuditEvent
from app.services.mediup import source_reports
from tests.mediup.engine_result import record
from tests.mediup.test_gate_api import _confirm, _read, _ready, _sealed
from tests.mediup.test_intake_api import ACTOR


async def test_source_link_receipt_is_idempotent_and_case_scoped(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    settings.mediup_features = ["summary"]
    cid = await _ready(client, [record()])
    other = await _sealed(client, 1, idem="source-reports-other")
    await _read([record()])
    await _confirm(client, other)
    base = f"/api/v1/cases/{cid}"
    revision = (await client.get(base + "/summary-revisions/latest")).json()
    item = next(
        item
        for section in revision["sections"]
        for item in section["items"]
        if item.get("citations")
    )
    body = {
        "revisionNo": revision["revisionNo"],
        "itemId": item["itemId"],
        "citationIndex": 0,
        "reasonCode": "PAGE_LOAD_FAILED",
    }
    create = base + "/source-reports"
    response = await client.post(create, json=body, headers=ACTOR)
    assert response.status_code == 200, response.text
    receipt = response.json()
    number = receipt["reportNo"]
    again = await client.post(create, json=body, headers=ACTOR)
    assert again.json() == receipt
    assert (await client.get(f"{create}/{number}")).json() == receipt
    assert (
        await client.get(f"/api/v1/cases/{other}/source-reports/{number}")
    ).status_code == 404
    assert (
        await client.post(create, json={**body, "citationIndex": 9999}, headers=ACTOR)
    ).status_code == 404
    assert (
        await client.post(create, json={**body, "text": "not accepted"}, headers=ACTOR)
    ).status_code == 422
    row = (
        await db_session.scalars(
            select(AuditEvent).where(AuditEvent.entity == source_reports.ENTITY)
        )
    ).one()
    assert row.detail == {
        "event": "REPORT_CREATE",
        "caseId": cid,
        "revisionNo": revision["revisionNo"],
        "itemId": item["itemId"],
        "citationIndex": 0,
        "reasonCode": "PAGE_LOAD_FAILED",
        "documentId": item["citations"][0]["documentId"],
    }
    assert (
        await db_session.scalars(source_reports.case_ids_for_receipt(number))
    ).one() == cid
    assert await source_reports.for_case(db_session, cid) == [receipt]


async def test_document_omission_receipt_is_case_scoped(client: AsyncClient) -> None:
    settings.mediup_features = ["summary"]
    cid = await _ready(client, [record()])
    other = await _sealed(client, 1, idem="document-report-other")
    await _read([record()])
    await _confirm(client, other)
    base = f"/api/v1/cases/{cid}"
    document = (await client.get(base + "/documents")).json()["items"][0]["documentId"]
    path = f"/documents/{document}/extraction-report"
    report = await client.post(base + path, headers=ACTOR)
    assert report.status_code == 200, report.text
    receipt = report.json()
    assert receipt["revisionNo"] is None
    assert receipt["reasonCode"] == "EXTRACTION_OMISSION"
    assert (await client.post(base + path, headers=ACTOR)).json() == receipt
    result = f"/source-reports/{receipt['reportNo']}"
    assert (await client.get(base + result)).json() == receipt
    assert (await client.get(f"/api/v1/cases/{other}" + result)).status_code == 404
    assert (
        await client.post(f"/api/v1/cases/{other}" + path, headers=ACTOR)
    ).status_code == 403
