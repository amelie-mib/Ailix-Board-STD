"""ADM 08.01 기술 지원과 장애 기록

TEST-ADM-INC-01: 외부 연결 없이 장애 기록과 조회 가능. 04.05 문의번호 연결, 중복 장애
연결, 메모 환자 정보 경고, 담당자 부재, 종결 뒤 변경 막기, 역할(운영자 · 시스템관리자)과
01.01 ③ 찾기(INC-)도 본다. 계정과 기록은 모두 합성이다.
"""

import socket
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import ErrorRecord
from app.services.console import errors
from tests.console.conftest import API, BROWSER, HOST, ORG, login, make

INCIDENTS = API + "/incidents"


def body(title: str = "처리 지연", **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"requestId": str(uuid4()), "title": title}
    data.update(over)
    return data


async def create(client: AsyncClient, **over: Any) -> dict[str, Any]:
    res = await client.post(INCIDENTS, headers=BROWSER, json=body(**over))
    assert res.status_code == 201, res.text
    data: dict[str, Any] = res.json()
    return data


async def act(client: AsyncClient, ref: str, version: int, **change: Any) -> Any:
    return await client.post(
        f"{INCIDENTS}/{ref}/actions",
        headers=BROWSER,
        json={"version": version, **change},
    )


async def test_incidents_are_recorded_and_read_without_outside_connections(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-INC-01: 기록 · 조회 · 조치가 밖으로 나가지 않는다(연결 시도 자체를
    막아 둔다). 감사에는 메모 본문이 없다"""

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("외부 연결 시도")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    await make(db_session, "ops01", "이운영", ops=["operator"], dept="의료정보팀")
    await make(db_session, "sys01", "박시스템", ops=["system_admin"], dept="전산팀")
    assert (await login(client, "ops01")).status_code == 200

    made = await create(
        client, component="QUEUE", causeArea="ENGINE", memo="처리 대기열 정체 확인"
    )
    assert made["ref"] == "INC-001" and made["state"] == "RECEIVED"
    assert made["owner"]["name"] == "이운영"
    listed = (await client.get(INCIDENTS, headers=BROWSER)).json()
    assert listed["openCount"] == 1 and listed["team"] == "운영팀"
    assert [i["ref"] for i in listed["items"]] == ["INC-001"]
    assert listed["can"] == {"edit": True, "bundle": False}
    assert "actions" not in listed["items"][0]

    owners = (await client.get(INCIDENTS + "/owners", headers=BROWSER)).json()
    sys_subject = next(o["subject"] for o in owners["items"] if o["name"] == "박시스템")
    res = await act(
        client,
        "inc-001",
        1,
        state="INVESTIGATING",
        ownerSubject=sys_subject,
        memo="엔진 담당에 전화",
        contactFailed=True,
    )
    assert res.status_code == 200, res.text
    after = res.json()
    assert after["state"] == "INVESTIGATING" and after["version"] == 2
    assert after["owner"]["name"] == "박시스템"
    kinds = [a["kind"] for a in after["actions"]]
    assert kinds == ["CREATE", "STATE", "OWNER", "CONTACT"]

    stale = await act(client, "INC-001", 1, memo="오래된 판")
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "INCIDENT_CHANGED"
    no_route = await act(client, "INC-001", 2, contactFailed=True)
    assert no_route.json()["error"]["code"] == "CONTACT_ROUTE_REQUIRED"

    closed = await act(client, "INC-001", 2, state="CLOSED")
    assert closed.status_code == 200 and closed.json()["closedAt"]
    again = await act(client, "INC-001", 3, memo="다시 열기")
    assert again.status_code == 422
    assert again.json()["error"]["code"] == "INCIDENT_CLOSED"
    listed = (await client.get(INCIDENTS, headers=BROWSER)).json()
    assert listed["openCount"] == 0

    rows = list(
        await db_session.scalars(
            select(AuditEvent)
            .where(AuditEvent.entity == "Incident")
            .order_by(AuditEvent.id)
        )
    )
    # 05.02 에서 만든 기록(구성 요소 있음)은 INCIDENT_NOTE 가 한 줄 더 남는다
    assert [r.detail["event"] for r in rows] == [
        "EVT-INCIDENT-CREATE",
        "INCIDENT_NOTE",
        "EVT-INCIDENT-UPDATE",
        "EVT-INCIDENT-UPDATE",
    ]
    assert rows[2].detail["changes"] == ["state", "owner", "contact"]
    for row in rows:
        assert "정체" not in str(row.detail) and "전화" not in str(row.detail)
        assert row.detail["incidentRef"] == "INC-001"


async def test_error_link_duplicate_and_memo_warning(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """04.05 문의번호 연결, 같은 구성 요소의 진행 중 장애는 연결 · 새로 만들기 중 고름,
    메모의 등록번호 같은 숫자는 저장 전 경고"""
    await make(db_session, "ops01", "이운영", ops=["operator"], dept="의료정보팀")
    for ref in ("ERR-0000ABCD", "ERR-0000ABCE"):
        db_session.add(
            ErrorRecord(
                id=str(uuid4()),
                tenant=ORG,
                error_ref=ref,
                group_ref="ERR-0000ABCD",
                kind=errors.PROCESS_FAILED,
                screen_id="04.11",
                code="CORRUPT",
                at=datetime.now(UTC),
            )
        )
    await db_session.commit()
    assert (await login(client, "ops01")).status_code == 200

    made = await create(client, component="SUMMARY", errorRef="err-0000abce")
    assert made["errorRefs"] == ["ERR-0000ABCE"]
    linked = await db_session.scalars(
        select(ErrorRecord.incident_ref).where(ErrorRecord.tenant == ORG)
    )
    assert set(linked) == {"INC-001"}
    # 04.05 INCIDENT_LINKED(errorRef, incidentRef), 05.02 INCIDENT_NOTE(본문 없음)
    events = [
        r.detail
        for r in await db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))
        if r.detail and r.detail.get("event") in ("INCIDENT_LINKED", "INCIDENT_NOTE")
    ]
    assert [(e["event"], e.get("errorRef"), e["incidentRef"]) for e in events] == [
        ("INCIDENT_LINKED", "ERR-0000ABCE", "INC-001"),
        ("INCIDENT_NOTE", None, "INC-001"),
    ]
    assert events[1]["component"] == "SUMMARY" and "memo" not in events[1]

    res = await client.post(
        INCIDENTS, headers=BROWSER, json=body("요약 지연", component="SUMMARY")
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "INCIDENT_DUPLICATE"
    assert res.json()["error"]["details"]["ref"] == "INC-001"
    joined = await client.post(
        INCIDENTS,
        headers=BROWSER,
        json=body("요약 지연", component="SUMMARY", linkTo="INC-001"),
    )
    assert joined.status_code == 200 and joined.json()["ref"] == "INC-001"
    assert joined.json()["actions"][-1]["kind"] == "LINK"
    fresh = await create(client, title="요약 지연", component="SUMMARY", forceNew=True)
    assert fresh["ref"] == "INC-002"

    res = await client.post(
        INCIDENTS, headers=BROWSER, json=body(memo="환자 12345678 문서 확인")
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "INCIDENT_MEMO_SUSPECT"
    assert "문서 접수번호" in res.json()["error"]["message"]
    kept = await create(client, memo="환자 12345678 문서 확인", allowSuspect=True)
    assert kept["ref"] == "INC-003"

    unknown = await client.post(
        INCIDENTS, headers=BROWSER, json=body(errorRef="ERR-FFFFFFFF")
    )
    assert unknown.status_code == 422

    # 01.01 ③ 찾기는 INC- 번호를 08.01 로 보낸다
    found = await client.get(
        API + "/overview/lookup", headers=BROWSER, params={"ref": "inc-002"}
    )
    assert found.status_code == 200, found.text
    assert found.json()["targetQuery"] == "/console/support?ref=INC-002"


async def test_only_operators_and_system_admins_open_incidents(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """08.01 머리 '운영자, 시스템관리자'. 보안담당자는 화면과 API 모두 403.
    담당자는 운영자나 시스템관리자만"""
    await make(db_session, "sec01", "한보안", ops=["security_officer"], dept="보안팀")
    await make(db_session, "sys01", "박시스템", ops=["system_admin"], dept="전산팀")
    assert (await login(client, "sec01")).status_code == 200
    assert (await client.get(INCIDENTS, headers=BROWSER)).status_code == 403
    page = await client.get(HOST + "/console/support", headers=BROWSER)
    assert page.status_code == 403

    assert (await login(client, "sys01")).status_code == 200
    listed = (await client.get(INCIDENTS, headers=BROWSER)).json()
    assert listed["can"] == {"edit": True, "bundle": True}
    for path in ("/console/support", "/console/support/new?errorRef=ERR-0000ABCD"):
        assert (await client.get(HOST + path, headers=BROWSER)).status_code == 200
    made = await create(client)
    sec = await db_session.scalar(
        select(AuditEvent.id).where(AuditEvent.entity == "Incident")
    )
    assert sec is not None
    from app.models.local_account import LocalAccount

    officer = await db_session.scalar(
        select(LocalAccount.subject).where(LocalAccount.login == "sec01")
    )
    res = await act(client, made["ref"], 1, ownerSubject=officer)
    assert res.status_code == 422 and res.json()["error"]["code"] == "OWNER_INVALID"
