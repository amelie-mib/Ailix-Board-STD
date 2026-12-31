"""ADM 01.02 알림 상세와 조치 이력 (TEST-ADM-AL-01)

밤사이 처리 마감 규칙(05.04)으로 생긴 합성 알림만 쓴다. TEST-ADM-AL-01(12-16 Figma):
알림 조건이 풀린 것을 확인하기 전에는 해결로 표시하지 않음. 조건이 풀리면 자동 해결,
30분 재발이 없으면 종료, 30분 안에 재발하면 같은 알림이 진행 중으로 돌아감. 원인은
08.01 장애 기록을 이어 적고 그 전에는 '원인 확인 전'(PO 결정 Q-174). 담당 지정이
서버에서 409 · 422 · 403 을 지키는지도 본다.
"""

from datetime import datetime, time, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import OpsAlert
from app.models.local_account import LocalAccount
from app.models.mediup import DocumentReading, ReadingStatus
from app.services import clock
from app.services.console import accounts, alerts, overview
from tests.console.conftest import API, BROWSER, HOST, ORG, login, make, setting
from tests.console.test_jobs import audit, new_case, team
from tests.console.test_overview import AUTO_INTAKE

NOTE = "합성 메모: 엔진 대기열 확인"


@pytest.fixture(autouse=True)
def fresh_rules() -> None:
    alerts._checked.clear()
    alerts._collected.clear()


def late(days: int) -> datetime:
    """며칠 전(서울) 처리 마감(기본 07:00) 뒤 시각. 이벤트는 시각 순이라 과거로"""
    day = accounts.today() + timedelta(days=days)
    return datetime.combine(day, time(23, 0), clock.zone())


async def raised(db: AsyncSession) -> OpsAlert:
    await setting(db, "intake", AUTO_INTAKE)
    people = await team(db)
    await new_case(db, people["kim"], 1, readings=(ReadingStatus.QUEUED,), visit=0)
    alert = await alerts.check_rules(db, ORG, late(-2), force=True)
    assert alert is not None
    return alert


async def view(client: AsyncClient, ref: str = "ALT-001") -> dict[str, Any]:
    response = await client.get(API + f"/alerts/{ref}", headers=BROWSER)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_unconfirmed_cause_is_never_normal_or_resolved(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AL-01: 미확인 원인을 정상이나 해결로 표시하지 않음"""
    await raised(db_session)
    assert (await login(client, "ops01")).status_code == 200
    body = await view(client)
    assert (body["ref"], body["level"], body["status"]) == (
        "ALT-001",
        "WARNING",
        "OPEN",
    )
    assert body["cause"] is None and body["assignee"] is None
    assert body["impact"] == ["DELAY"]
    assert [(e["event"], e["result"], e["count"]) for e in body["events"]] == [
        ("RAISED", "PENDING", 1)
    ]
    assert body["jobsHref"] == "/console/jobs?chip=TODAY"

    # 같은 원인 재발: 같은 날은 더하지 않고, 다음 날은 기존 알림에 이벤트
    assert await alerts.check_rules(db_session, ORG, late(-2), force=True) is None
    again = await alerts.check_rules(db_session, ORG, late(-1), force=True)
    assert again is not None and alerts.label(again.seq) == "ALT-001"
    assert len(list(await db_session.scalars(select(OpsAlert)))) == 1
    body = await view(client)
    assert [e["event"] for e in body["events"]] == ["RAISED", "RECURRED"]

    # 담당을 정해도 '조치 중'까지. 원인을 확인하기 전에는 해결로 넘어가지 않는다
    ops = (await view(client))["assignees"]
    target = next(p for p in ops if p["name"] == "이운영")
    saved = await client.post(
        API + "/alerts/ALT-001/assign",
        json={
            "assigneeRef": target["ref"],
            "note": NOTE,
            "expectedVersion": body["version"],
            "requestId": str(uuid4()),
        },
        headers=BROWSER,
    )
    assert saved.status_code == 200, saved.text
    after = saved.json()
    assert after["status"] == "ACTING" and after["cause"] is None
    assert after["assignee"]["name"] == "이운영"
    assert [e["event"] for e in after["events"]][-3:] == ["ASSIGNED", "STATUS", "NOTE"]
    assert all(e["result"] != "RESOLVED" for e in after["events"])


async def processing(db: AsyncSession, state: str) -> None:
    """합성 접수 건의 읽기 상태를 바꿔 '처리 중' 조건을 켜고 끈다"""
    await db.execute(update(DocumentReading).values(status=state))
    await db.commit()


async def status(db: AsyncSession, seq: int = 1) -> str:
    db.expire_all()
    row = await db.scalar(select(OpsAlert).where(OpsAlert.seq == seq))
    assert row is not None
    return row.status


async def test_condition_clears_resolves_closes_or_reopens(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEST-ADM-AL-01: 조건이 풀린 것을 확인하기 전에는 해결이 아니다. 풀리면 자동 해결,
    30분 안에 재발하면 같은 알림이 진행 중으로, 30분 재발이 없으면 종료"""
    await raised(db_session)
    start = late(-2)

    # 조건을 재지 못하면(값을 읽지 못함) 해결로 바꾸지 않는다
    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("readiness down")

    await processing(db_session, ReadingStatus.FAILED)
    with monkeypatch.context() as m:
        m.setattr(overview, "readiness", broken)
        await alerts.check_rules(
            db_session, ORG, start + timedelta(minutes=5), force=True
        )
    assert await status(db_session) == alerts.OPEN

    # 조건이 남아 있으면 그대로
    await processing(db_session, ReadingStatus.QUEUED)
    await alerts.check_rules(db_session, ORG, start + timedelta(minutes=6), force=True)
    assert await status(db_session) == alerts.OPEN

    # 조건이 풀린 것을 확인하면 자동 해결(시각은 상태 변경 이벤트)
    await processing(db_session, ReadingStatus.FAILED)
    resolved = start + timedelta(minutes=10)
    await alerts.check_rules(db_session, ORG, resolved, force=True)
    assert await status(db_session) == alerts.RESOLVED

    # 30분 안에 재발: 새 알림이 아니라 같은 알림이 진행 중으로
    await alerts.close_due(db_session, ORG, resolved + timedelta(minutes=29))
    assert await status(db_session) == alerts.RESOLVED
    await processing(db_session, ReadingStatus.QUEUED)
    again = await alerts.check_rules(
        db_session, ORG, resolved + timedelta(minutes=20), force=True
    )
    assert again is not None and alerts.label(again.seq) == "ALT-001"
    assert await status(db_session) == alerts.OPEN
    assert len(list(await db_session.scalars(select(OpsAlert)))) == 1

    # 다시 풀리고 30분 동안 재발이 없으면 종료
    await processing(db_session, ReadingStatus.FAILED)
    second = resolved + timedelta(minutes=30)
    await alerts.check_rules(db_session, ORG, second, force=True)
    assert await status(db_session) == alerts.RESOLVED
    await alerts.close_due(db_session, ORG, second + timedelta(minutes=29))
    await db_session.commit()
    assert await status(db_session) == alerts.RESOLVED
    await alerts.close_due(db_session, ORG, second + timedelta(minutes=30))
    await db_session.commit()
    assert await status(db_session) == alerts.CLOSED

    # 종료 뒤 재발은 새 알림(다음 날 처리 마감 뒤)
    await processing(db_session, ReadingStatus.QUEUED)
    fresh = await alerts.check_rules(db_session, ORG, late(-1), force=True)
    assert fresh is not None and alerts.label(fresh.seq) == "ALT-002"

    assert (await login(client, "ops01")).status_code == 200
    body = await view(client)
    assert body["status"] == "CLOSED" and body["cause"] is None
    statuses = [e["result"] for e in body["events"] if e["event"] == "STATUS"]
    assert statuses == ["RESOLVED", "OPEN", "RESOLVED", "CLOSED"]
    changed = [
        r.detail
        for r in await db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))
        if r.detail and r.detail.get("event") == "ALERT_STATUS_CHANGED"
    ]
    assert [(d["before"], d["after"], d["reason"]) for d in changed] == [
        ("OPEN", "RESOLVED", "CLEARED"),
        ("RESOLVED", "OPEN", "RECURRED"),
        ("OPEN", "RESOLVED", "CLEARED"),
        ("RESOLVED", "CLOSED", "NO_RECURRENCE"),
    ]


async def test_cause_comes_from_the_linked_incident(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """01.02 원인은 [장애 기록 만들기](08.01, 알림 번호 연결)로, 배너는 그 원인 요약.
    장애 기록이 없으면 '원인 확인 전'(Q-174)"""
    await raised(db_session)
    assert (await login(client, "ops01")).status_code == 200
    assert (await view(client))["cause"] is None
    made = await client.post(
        API + "/incidents",
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "title": "처리 대기열 정체",
            "causeArea": "ENGINE",
            "alertRef": "alt-001",
        },
    )
    assert made.status_code == 201, made.text
    body = await view(client)
    assert body["cause"] == {
        "ref": made.json()["ref"],
        "title": "처리 대기열 정체",
        "causeArea": "ENGINE",
    }
    assert (body["events"][-1]["event"], body["events"][-1]["result"]) == (
        "LINKED",
        made.json()["ref"],
    )
    # 해결 버튼은 없다: 원인을 이어도 상태는 그대로
    assert body["status"] == "OPEN"
    unknown = await client.post(
        API + "/incidents",
        headers=BROWSER,
        json={"requestId": str(uuid4()), "title": "x", "alertRef": "ALT-999"},
    )
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "ALERT_REF_UNKNOWN"


async def test_assign_checks_version_assignee_and_role(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑥ 담당 지정: 409(버전, 끝난 알림), 422(운영 역할 아님), 403(역할).

    감사에는 메모 원문을 남기지 않는다.
    """
    await raised(db_session)
    assert (await login(client, "ops01")).status_code == 200
    body = await view(client)
    ops = body["assignees"]
    # 같은 병원 운영 역할 계정만 후보. 의사 계정은 없다
    assert {p["name"] for p in ops} == {"이운영", "박시스", "강계정"}
    sys_ref = next(p["ref"] for p in ops if p["name"] == "박시스")

    def payload(ref: str, version: int) -> dict[str, Any]:
        return {
            "assigneeRef": ref,
            "note": NOTE,
            "expectedVersion": version,
            "requestId": str(uuid4()),
        }

    query = select(LocalAccount).where(LocalAccount.tenant == ORG)
    people = {p.display: p for p in await db_session.scalars(query)}
    doctor = accounts.reference(people["김의료"])
    wrong = await client.post(
        API + "/alerts/ALT-001/assign", json=payload(doctor, 1), headers=BROWSER
    )
    assert wrong.status_code == 422
    assert wrong.json()["error"]["code"] == "ASSIGNEE_NOT_ALLOWED"

    first = await client.post(
        API + "/alerts/ALT-001/assign", json=payload(sys_ref, 1), headers=BROWSER
    )
    assert first.status_code == 200 and first.json()["version"] == 2
    stale = await client.post(
        API + "/alerts/ALT-001/assign", json=payload(sys_ref, 1), headers=BROWSER
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["message"] == (
        "다른 담당자가 먼저 변경했습니다. 최신 내용을 불러왔습니다."
    )
    missing = await client.get(API + "/alerts/ALT-999", headers=BROWSER)
    assert missing.status_code == 404

    # 끝난 알림은 담당을 바꾸지 않는다
    row = await db_session.scalar(select(OpsAlert))
    assert row is not None
    row.status = alerts.CLOSED
    await db_session.commit()
    closed = await client.post(
        API + "/alerts/ALT-001/assign", json=payload(sys_ref, 2), headers=BROWSER
    )
    assert closed.status_code == 409
    assert closed.json()["error"]["code"] == "ALERT_CLOSED"

    # 계정관리자는 01.02 를 볼 수도 지정할 수도 없다(서버에서 막음)
    assert (await login(client, "acct01")).status_code == 200
    assert (
        await client.get(API + "/alerts/ALT-001", headers=BROWSER)
    ).status_code == 403
    denied = await client.post(
        API + "/alerts/ALT-001/assign", json=payload(sys_ref, 2), headers=BROWSER
    )
    assert denied.status_code == 403

    assigned = await audit(db_session, "ALERT_ASSIGNED")
    assert [e["alert"] for e in assigned] == ["ALT-001"]
    changed = await audit(db_session, "ALERT_STATUS_CHANGED")
    assert [(e["before"], e["after"]) for e in changed] == [("OPEN", "ACTING")]
    notes = await audit(db_session, "ALERT_NOTE")
    assert [e["length"] for e in notes] == [len(NOTE)]
    assert all(NOTE not in str(e) for e in assigned + changed + notes)


async def test_alert_screen_routes(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """화면 이동: 01.01 ⑦ → 01.02, 05.01 [운영 알림 보기]도 01.02 로"""
    await make(db_session, "ops09", "한운영", ops=["operator"])
    assert (await login(client, "ops09")).status_code == 200
    empty = await client.get(HOST + "/console/alerts", follow_redirects=False)
    assert empty.headers["location"] == "/console/overview"
    await raised(db_session)
    assert (await login(client, "ops01")).status_code == 200
    screen = await client.get(HOST + "/console/alerts/ALT-001")
    assert screen.status_code == 200
    assert 'data-screen="alert"' in screen.text
    listing = await client.get(HOST + "/console/alerts", follow_redirects=False)
    assert listing.status_code == 303
    assert listing.headers["location"] == "/console/alerts/ALT-001"
    home = await client.get(API + "/overview", headers=BROWSER)
    [todo] = [t for t in home.json()["todos"] if t["type"] == "ALERT"]
    assert todo["targetQuery"] == "/console/alerts/ALT-001"
    assert (todo["level"], todo["code"]) == ("WARNING", "CUTOFF_PROCESSING")


async def test_engine_copy_alert_resolves_when_no_copy_is_left(
    db_session: AsyncSession,
) -> None:
    """01.02 Q-174: 엔진 사본 정리 지연 알림도 남은 사본이 0 인 것을 재면 해결"""
    from app.models.mediup import EngineCopy
    from app.services import engine_cleanup

    left = EngineCopy(
        document_id=1,
        reading_id=None,
        file_id="file-left",
        job_ids=["job-1"],
        state="failed",
        purged_response_ids=[],
        # 24시간 넘게 남은 사본만 센다
        created_at=clock.now() - timedelta(hours=25),
        tried_at=clock.now(),
        attempts=1,
    )
    db_session.add(left)
    await db_session.commit()
    await engine_cleanup.alert(db_session, ORG)
    assert await status(db_session) == alerts.OPEN
    left.state = "deleted"
    await db_session.commit()
    await engine_cleanup.alert(db_session, ORG)
    assert await status(db_session) == alerts.RESOLVED
