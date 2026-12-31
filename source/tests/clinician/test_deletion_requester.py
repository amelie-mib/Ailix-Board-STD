"""03.05 삭제 요청 가능자는 접수 계정과 담당 의료진(12-15 PO 지시)

담당 교수 범위로 보는 전공의 · 진료지원은 담당 교수의 건을 열 수는 있어도 삭제를 요청할
수 없다(403, 거부도 감사). 자기가 직접 접수한 건이면 접수 계정으로 요청한다. 재접수의
'삭제도 요청' 예약도 같은 규칙이다. 계정 · 문서는 모두 합성이다.
"""

from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.mediup import CaseDeletionRequest
from tests.clinician.cases_helpers import (
    CASES,
    V2,
    person,
    read,
    signed_in,
    supervise,
    two_records,
    upload,
)
from tests.clinician.test_patient_check import INTAKE, staff_intake
from tests.console.conftest import console_env  # noqa: F401 — autouse
from tests.mediup.test_intake_api import FILENAME, _pdf

REQUEST = {"reasonCode": "WRONG_UPLOAD"}


async def denials(db: AsyncSession) -> list[dict[str, Any]]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [
        r.detail
        for r in rows
        if r.detail
        and r.detail.get("event") == "CASE_ACCESS_DENIED"
        and r.detail.get("reason") == "deletion_requester"
    ]


async def requested(db: AsyncSession) -> int:
    return len(list(await db.scalars(select(CaseDeletionRequest))))


async def delegated_upload(
    client: AsyncClient, h: dict[str, str], assignee: str, tag: str
) -> str:
    """전공의 · 진료지원이 담당 교수 앞으로 직접 접수한다(접수 계정 = 본인)"""
    res = await client.post(
        V2,
        json={"uploads": [{"uploadKey": "k0"}], "assigneeId": assignee},
        headers={**h, "Idempotency-Key": f"own-{tag}"},
    )
    assert res.status_code == 201, res.text
    case_id: str = res.json()["caseId"]
    put = await client.put(
        f"{V2}/{case_id}/uploads/k0",
        files=[("files", (FILENAME, _pdf(tag), "application/pdf"))],
        headers=h,
    )
    assert put.status_code == 201, put.text
    return case_id


async def team(db: AsyncSession) -> dict[str, Any]:
    prof = await person(db, "doc01", "김교수")
    res = await person(db, "res01", "박전공", position="RESIDENT")
    sup = await person(db, "sup01", "최지원", role="support", position=None)
    # 문서접수 계정이 있어야 대리 접수가 켜진다
    await person(db, "int01", "정접수", role="intake", position=None)
    await supervise(db, res, prof)
    await supervise(db, sup, prof)
    return {"prof": prof, "res": res, "sup": sup}


async def test_resident_cannot_request_deletion_of_the_professors_case(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """전공의가 담당 교수 건 요청 → 403, 거부 감사, 버튼 숨김"""
    await team(db_session)
    prof = await signed_in(client, "doc01")
    case = await upload(client, prof)
    await read(two_records())

    res = await signed_in(client, "res01")
    view = await client.get(f"{CASES}/{case}/removal", headers=res)
    assert view.status_code == 200, view.text
    assert view.json()["canDelete"] is False and view.json()["alsoDelete"] is False
    denied = await client.post(
        f"{V2}/{case}/deletion-request", json=REQUEST, headers=res
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "CASE_ACTION_FORBIDDEN"
    assert await requested(db_session) == 0
    [entry] = await denials(db_session)
    assert entry["operation"] == "deletion_request"
    assert entry["subject"].startswith("person:")

    # 담당 의료진은 그대로 요청한다(같은 브라우저라 다시 로그인)
    prof = await signed_in(client, "doc01")
    ok = await client.post(f"{V2}/{case}/deletion-request", json=REQUEST, headers=prof)
    assert ok.status_code == 201, ok.text


async def test_resident_and_support_may_request_their_own_intake(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """전공의 · 진료지원이 직접 접수한 건 → 접수 계정으로 요청 성공(진료지원은 삭제
    권한이 없어도 접수 권한으로)"""
    people = await team(db_session)
    res = await signed_in(client, "res01")
    by_resident = await delegated_upload(client, res, people["prof"].subject, "r")
    sup = await signed_in(client, "sup01")
    by_support = await delegated_upload(client, sup, people["prof"].subject, "s")
    await read(two_records())

    # 같은 브라우저라 사람마다 다시 로그인한다
    res = await signed_in(client, "res01")
    view = await client.get(f"{CASES}/{by_resident}/removal", headers=res)
    assert view.json()["canDelete"] is True
    first = await client.post(
        f"{V2}/{by_resident}/deletion-request", json=REQUEST, headers=res
    )
    assert first.status_code == 201, first.text
    sup = await signed_in(client, "sup01")
    second = await client.post(
        f"{V2}/{by_support}/deletion-request", json=REQUEST, headers=sup
    )
    assert second.status_code == 201, second.text
    assert await requested(db_session) == 2
    assert await denials(db_session) == []


async def test_intake_staff_may_request_their_own_intake(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """문서접수가 자기 접수 건 요청 → 성공"""
    people = await team(db_session)
    h = await signed_in(client, "int01")
    case = await staff_intake(client, h, people["prof"].subject, "i")
    await read(two_records())
    ok = await client.post(
        f"{INTAKE}/cases/{case}/deletion-request", json=REQUEST, headers=h
    )
    assert ok.status_code == 201, ok.text
    assert await requested(db_session) == 1


async def test_reintake_deletion_schedule_follows_the_same_rule(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """재접수 '삭제도 요청' 예약: 담당 교수 건이면 403(거부 감사),
    직접 접수한 건이면 예약"""
    people = await team(db_session)
    prof = await signed_in(client, "doc01")
    theirs = await upload(client, prof)
    res = await signed_in(client, "res01")
    mine = await delegated_upload(client, res, people["prof"].subject, "m")
    await read(two_records() + two_records()[:1])

    def reintake(old: str) -> dict[str, Any]:
        return {
            "uploads": [{"uploadKey": "k0"}],
            "replaces": old,
            "replaceReason": "DOCUMENTS_CHANGED",
            "deleteReplaced": True,
        }

    denied = await client.post(
        V2, json=reintake(theirs), headers={**res, "Idempotency-Key": "re-t"}
    )
    assert denied.status_code == 403, denied.text
    [entry] = await denials(db_session)
    assert entry["operation"] == "reintake_deletion_schedule"

    ok = await client.post(
        V2, json=reintake(mine), headers={**res, "Idempotency-Key": "re-m"}
    )
    assert ok.status_code == 201, ok.text
    assert len(await denials(db_session)) == 1


async def open_case(
    client: AsyncClient, h: dict[str, str], tag: str, assignee: str | None = None
) -> str:
    """파일 둘 중 하나만 올린 미제출 접수"""
    body: dict[str, Any] = {"uploads": [{"uploadKey": "k0"}, {"uploadKey": "k1"}]}
    if assignee:
        body["assigneeId"] = assignee
    res = await client.post(
        V2, json=body, headers={**h, "Idempotency-Key": f"open-{tag}"}
    )
    assert res.status_code == 201, res.text
    case_id: str = res.json()["caseId"]
    put = await client.put(
        f"{V2}/{case_id}/uploads/k0",
        files=[("files", (FILENAME, _pdf(tag), "application/pdf"))],
        headers=h,
    )
    assert put.status_code == 201, put.text
    return case_id


async def test_discarding_an_open_case_follows_the_same_rule(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """PR 리뷰 영역 1: 미제출 접수 버리기도 접수 계정과 담당 의료진만. 전공의가 담당
    교수의 미제출 접수를 버리면 403(거부 감사), 자기가 직접 접수한 건은 버린다"""
    people = await team(db_session)
    prof = await signed_in(client, "doc01")
    theirs = await open_case(client, prof, "t")
    res = await signed_in(client, "res01")
    mine = await open_case(client, res, "m", people["prof"].subject)

    denied = await client.delete(f"{V2}/{theirs}", headers=res)
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "CASE_ACTION_FORBIDDEN"
    [entry] = await denials(db_session)
    assert entry["operation"] == "discard_open_case"

    ok = await client.delete(f"{V2}/{mine}", headers=res)
    assert ok.status_code == 204, ok.text
    # 담당 의료진은 그대로 버린다
    prof = await signed_in(client, "doc01")
    own = await client.delete(f"{V2}/{theirs}", headers=prof)
    assert own.status_code == 204, own.text
    assert len(await denials(db_session)) == 1
