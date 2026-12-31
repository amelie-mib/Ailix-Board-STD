"""의료진 04.07 문서 목록 · 04.08 원문과 추출 결과 서버 시험(묶음 5)

TEST-A26-0407 · 0405 · 0408. 계정, 문서, 엔진 응답은 모두 합성이다.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import Case
from app.services import clinical_context
from app.services.mediup import purge
from app.services.mediup.actor import SYSTEM
from tests.clinician.cases_helpers import CASES, V2, person, signed_in, upload
from tests.clinician.test_summary import events, ready_case
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)

pytestmark = pytest.mark.asyncio


async def test_document_list_rows_and_search_keep_no_query_text(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0407: 문서 수 · 유형 · 작성일 · 쪽 수 · 처리 상태

    검색어 원문은 남기지 않는다.
    """
    h, case = await ready_case(client, db_session)
    res = await client.get(f"{CASES}/{case}/documents?enter=true", headers=h)
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    assert len(items) == 2
    for row in items:
        assert set(row) == {
            "docRef",
            "fileName",
            "type",
            "typeNo",
            "recordDate",
            "pages",
            "status",
            "extract",
            "openable",
            "scope",
        }
        assert row["status"] in ("done", "other") and row["openable"] is True
        assert row["pages"] == 2
    secret = "검색어원문"
    res = await client.get(f"{CASES}/{case}/documents?q={secret}", headers=h)
    body = res.json()
    assert body["items"] == [] and body["searched"] is True
    # 칩 건수는 검색어와 관계없이 접수 건 전체 기준(12-15 PO)
    assert body["counts"]["all"] == 2
    logged = await events(db_session, "EVT-CLN-04.07")
    assert [e["searched"] for e in logged] == [False, True]
    assert logged[1]["count"] == 0
    assert secret not in str(logged)
    # 화면을 다시 그리는 조회(enter 없음, 검색 없음)는 남기지 않는다
    await client.get(f"{CASES}/{case}/documents", headers=h)
    assert len(await events(db_session, "EVT-CLN-04.07")) == 2


async def test_document_view_records_open_and_view_without_values(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0408: 추출 결과는 묶음별, 행마다 단위 · 날짜 · 쪽

    DOC_OPEN · DOC_VIEW 는 문서 · 쪽 번호만 남긴다.
    """
    h, case = await ready_case(client, db_session)
    doc = (await client.get(f"{CASES}/{case}/documents", headers=h)).json()["items"][0]
    url = f"{CASES}/{case}/documents/{doc['docRef']}"
    res = await client.get(f"{url}?page=2&via=list", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["docRef"] == doc["docRef"] and body["pages"] == 2
    assert body["extract"] == "ok"
    # 사이드바 목차와 검토 묶음(04.08 ~ 04.10). 목차는 절 순서 · 이름 · 상태만
    summary = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["outline"] == [
        {"order": s["order"], "title": s["title"], "status": s["status"]}
        for s in summary["revision"]["sections"]
    ]
    assert body["outline"]
    assert body["settings"]["review"] is True
    assert body["review"] == summary["review"]
    for group in body["groups"]:
        assert group["group"] in {
            "diagnosis",
            "procedure",
            "medication",
            "result",
            "imaging",
            "allergy",
        }
        for row in group["rows"]:
            assert {"name", "value", "unit", "date", "page"} <= set(row)
    opened = await events(db_session, "DOC_OPEN")
    viewed = await events(db_session, "DOC_VIEW")
    assert opened[0]["document"] == doc["docRef"] and opened[0]["via"] == "list"
    assert viewed[0]["page"] == 2
    values = [r["value"] for g in body["groups"] for r in g["rows"] if r["value"]]
    assert all(v not in str(opened + viewed) for v in values)
    # 쪽만 바꾼 조회는 DOC_VIEW 만
    await client.get(f"{url}?page=1", headers=h)
    assert len(await events(db_session, "DOC_OPEN")) == 1
    assert len(await events(db_session, "DOC_VIEW")) == 2


async def test_wrong_document_is_refused_like_a_missing_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """잘못된 문서 연결 차단: 이 접수 건에 없는 문서는 404 DOC_NOT_FOUND"""
    h, case = await ready_case(client, db_session)
    res = await client.get(f"{CASES}/{case}/documents/nope", headers=h)
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "DOC_NOT_FOUND"
    res = await client.get(f"{CASES}/{case}/documents/x?via=other", headers=h)
    assert res.status_code == 422


async def test_document_list_needs_patient_confirmation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """환자 확인 전에는 문서 목록을 열지 않는다(파일명이 실린다)"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h, count=1)
    res = await client.get(f"{CASES}/{case}/documents", headers=h)
    assert res.status_code in (403, 409), res.text


async def test_purged_case_document_open_is_not_found(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """완전 삭제(purged) 접수 건은 문서 목록 · 원문 · 원문 쪽 모두 열리지 않는다(404)"""
    h, case = await ready_case(client, db_session)
    doc = (await client.get(f"{CASES}/{case}/documents", headers=h)).json()["items"][0]
    before = await client.get(
        f"{V2}/{case}/documents/{doc['docRef']}/pages/1", headers=h
    )
    assert before.status_code == 200, before.text
    row = await db_session.scalar(select(Case).where(Case.public_id == case))
    assert row is not None
    clinical_context.system(db_session)  # 보존 기간 파기는 서버 작업(12-22 PO)
    await purge.purge_case(db_session, row, purge.RETENTION_EXPIRED, SYSTEM)
    assert (await client.get(f"{CASES}/{case}/documents", headers=h)).status_code == 404
    res = await client.get(f"{CASES}/{case}/documents/{doc['docRef']}", headers=h)
    assert res.status_code == 404, res.text
    assert res.json()["error"]["code"] == "CASE_NOT_AVAILABLE"
    page = await client.get(f"{V2}/{case}/documents/{doc['docRef']}/pages/1", headers=h)
    assert page.status_code == 404, page.text
    assert not page.headers["content-type"].startswith("image/")


async def test_overlay_source_open_keeps_the_method_only(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0408a: SOURCE_OPEN(문서, 쪽, 열린 방식: 겹침). 다른 방식 이름은 422"""
    h, case = await ready_case(client, db_session)
    doc = (await client.get(f"{CASES}/{case}/documents", headers=h)).json()["items"][0]
    url = f"{CASES}/{case}/events"
    event = {"event": "SOURCE_OPEN", "documentId": doc["docRef"], "page": 1}
    res = await client.post(url, json={**event, "method": "overlay"}, headers=h)
    assert res.status_code == 204, res.text
    logged = await events(db_session, "SOURCE_OPEN")
    assert logged[-1]["method"] == "overlay"
    res = await client.post(url, json={**event, "method": "popup"}, headers=h)
    assert res.status_code == 422
