"""ADM 08.06a 외부 지원 건별 임시 계정

TEST-ADM-VENDOR-01: 만료 뒤 로그인 거부, 사용 중 세션은 다음 요청에서 종료, 환자 데이터
API 거부, 모든 행위 감사. 자기 요청 자기 승인 불가, 지정 승인자,
무기한 · 범위 초과 거부, 회수, 역할 검사도 본다. 계정과 기록은 모두 합성이다.
"""

from datetime import date, time, timedelta
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import ConsoleSession, VendorAccount
from app.services.console import audit_trail
from app.services.console import sessions as console_sessions
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    ORG,
    Freeze,
    login,
    make,
    no_leak,
    past_day,
)

VENDOR = API + "/vendor-accounts"


def ask(day: date, approver: str, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "requestId": str(uuid4()),
        "ticketRef": "SUP-012",
        "affiliation": "AI 엔진사",
        "purpose": "백업 검증 실패 지원",
        "allowedMenus": ["HEALTH", "BACKUP"],
        "startsAt": f"{day.isoformat()}T09:00",
        "expiresAt": f"{day.isoformat()}T13:00",
        "approverRef": approver,
    }
    data.update(over)
    return data


async def events(db: AsyncSession, name: str) -> list[AuditEvent]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r for r in rows if (r.detail or {}).get("event") == name]


async def test_expired_account_is_refused_and_every_action_is_audited(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-VENDOR-01"""
    day = past_day()
    frozen(day, time(8, 30))
    await make(db_session, "ops01", "이운영", ops=["operator"], dept="의료정보팀")
    sec1 = await make(db_session, "sec01", "한보안", ops=["security_officer"])
    await make(db_session, "sec02", "윤보안", ops=["security_officer"])
    assert (await login(client, "ops01")).status_code == 200

    listed = (await client.get(VENDOR, headers=BROWSER)).json()
    assert {a["name"] for a in listed["approvers"]} == {"한보안", "윤보안"}
    assert listed["can"] == {"request": True, "approve": False}

    endless = await client.post(
        VENDOR,
        headers=BROWSER,
        json=ask(day, sec1.subject, expiresAt=f"{day.isoformat()}T23:59"),
    )
    assert endless.status_code == 422
    assert endless.json()["error"]["code"] == "VENDOR_WINDOW_INVALID"
    next_day = await client.post(
        VENDOR,
        headers=BROWSER,
        json=ask(
            day,
            sec1.subject,
            expiresAt=f"{(day + timedelta(days=1)).isoformat()}T10:00",
        ),
    )
    assert next_day.status_code == 422
    backwards = await client.post(
        VENDOR, headers=BROWSER, json=ask(day, sec1.subject, expiresAt=f"{day}T08:00")
    )
    assert backwards.status_code == 422

    made = await client.post(VENDOR, headers=BROWSER, json=ask(day, sec1.subject))
    assert made.status_code == 201, made.text
    assert made.json()["accountRef"] == "AP-001"
    assert made.json()["state"] == "REQUESTED" and made.json()["loginId"] is None

    assert (await login(client, "sec02")).status_code == 200
    other = await client.post(
        VENDOR + "/AP-001/approve", headers=BROWSER, json={"version": 1}
    )
    assert other.status_code == 409
    assert other.json()["error"]["code"] == "VENDOR_APPROVER_MISMATCH"

    assert (await login(client, "sec01")).status_code == 200
    ok = await client.post(
        VENDOR + "/AP-001/approve", headers=BROWSER, json={"version": 1}
    )
    assert ok.status_code == 200, ok.text
    cred = ok.json()["credentials"]
    size = len(cred["password"])  # 실패해도 값이 찍히지 않게 길이만 비교한다
    assert cred["loginId"] == "ext-001" and size >= 20
    row = await db_session.scalar(select(VendorAccount))
    assert row is not None
    no_leak(cred["password"], row.password_hash or "")
    again = (await client.get(VENDOR, headers=BROWSER)).json()["items"][0]
    # 시작 전 승인: 아직 로그인할 수 없다
    assert "credentials" not in again and again["state"] == "APPROVED"
    early = await login(client, "ext-001", cred["password"])
    assert early.status_code == 401

    # 사용 중: 허용 메뉴의 조회만
    frozen(day, time(10, 0))
    signed = await login(client, "ext-001", cred["password"])
    assert signed.status_code == 200, signed.text
    assert signed.json()["next"] == "/console/health"
    me = (await client.get(API + "/session", headers=BROWSER)).json()
    assert me["user"]["roles"] == [] and me["user"]["roleText"] == "AI 엔진사"
    # 허용 메뉴 HEALTH(05.01) · BACKUP(07.01, 묶음 10 에서 연결)
    assert [m["key"] for m in me["menu"]] == ["health", "system"]
    seen = await client.get(API + "/health", headers=BROWSER)
    assert seen.status_code == 200
    # 05.01 에서 열 수 없는 01.02 링크는 그리지 않는다
    assert seen.json()["can"] == {"detail": True, "alerts": False}
    assert (await client.get(API + "/health/QUEUE", headers=BROWSER)).status_code == 200
    page = await client.get(HOST + "/console/health", headers=BROWSER)
    assert page.status_code == 200
    blocked = [
        await client.post(
            API + "/health/QUEUE/recheck",
            headers=BROWSER,
            json={"requestId": str(uuid4())},
        ),
        await client.get(API + "/incidents", headers=BROWSER),
        await client.get(API + "/overview", headers=BROWSER),
        await client.get(VENDOR, headers=BROWSER),
        await client.get(HOST + "/console/overview", headers=BROWSER),
    ]
    assert [r.status_code for r in blocked] == [403, 403, 403, 403, 403]
    # 환자 데이터 API: 의료진 세션이 없으니 열리지 않는다
    cases = await client.get(HOST + "/api/v1/clinician/cases", headers=BROWSER)
    assert cases.status_code in (401, 403)

    actions = await events(db_session, "EXTERNAL_ACTION")
    denied = await events(db_session, "EXTERNAL_ACTION_DENIED")
    assert len(actions) >= 2 and len(denied) == 5
    for e in actions + denied:
        assert e.actor == "ext-001" and e.detail["org"] == "AI 엔진사"
        assert e.detail["actorType"] == "EXTERNAL"
    known = await audit_trail.people(db_session, ORG)
    who = audit_trail.actor_of(actions[0], known)
    assert (who.kind, who.org) == (audit_trail.EXTERNAL, "AI 엔진사")

    # 만료: 사용 중 세션은 다음 요청에서 끝나고 다시 로그인할 수 없다
    frozen(day, time(13, 1))
    gone = await client.get(API + "/health", headers=BROWSER)
    assert gone.status_code == 401
    left = await db_session.scalar(
        select(func.count())
        .select_from(ConsoleSession)
        .where(ConsoleSession.subject.startswith("vendor-"))
    )
    assert left == 0
    refused = await login(client, "ext-001", cred["password"])
    assert refused.status_code == 401
    assert len(await events(db_session, "EVT-VENDOR-ACCOUNT-EXPIRED")) == 1
    created = await events(db_session, "EVT-VENDOR-ACCOUNT-CREATED")
    assert len(created) == 1
    no_leak(cred["password"], str(created[0].detail))


async def test_an_overnight_ten_hour_account_lasts_past_midnight(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """Q-243: 기본도 최대도 10시간(설치 값). 날짜가 아니라 시간으로 재서 야간 운영
    작업(07.07) 중 자정에 끊기지 않는다. 10시간을 넘기면 거부"""
    day = past_day()
    frozen(day, time(19, 30))
    await make(db_session, "ops01", "이운영", ops=["operator"], dept="의료정보팀")
    sec1 = await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "ops01")).status_code == 200
    listed = (await client.get(VENDOR, headers=BROWSER)).json()
    assert listed["maxHours"] == 10
    later = (day + timedelta(days=1)).isoformat()
    window = {"startsAt": f"{day}T20:00", "expiresAt": f"{later}T06:00"}
    longer = await client.post(
        VENDOR,
        headers=BROWSER,
        json=ask(day, sec1.subject, **{**window, "expiresAt": f"{later}T06:10"}),
    )
    assert longer.status_code == 422
    made = await client.post(
        VENDOR, headers=BROWSER, json=ask(day, sec1.subject, **window)
    )
    assert made.status_code == 201, made.text
    assert (await login(client, "sec01")).status_code == 200
    ok = await client.post(
        VENDOR + "/AP-001/approve", headers=BROWSER, json={"version": 1}
    )
    cred = ok.json()["credentials"]

    # 자정을 넘어도 세션과 계정이 이어진다(세션은 쓰는 동안 연장된다)
    frozen(day, time(23, 58))
    assert (await login(client, "ext-001", cred["password"])).status_code == 200
    frozen(day + timedelta(days=1), time(0, 2))
    assert (await client.get(API + "/health", headers=BROWSER)).status_code == 200
    frozen(day + timedelta(days=1), time(5, 56))
    assert (await login(client, "ext-001", cred["password"])).status_code == 200
    frozen(day + timedelta(days=1), time(5, 59))
    assert (await client.get(API + "/health", headers=BROWSER)).status_code == 200
    # 시작부터 10시간이 지나면 끝난다
    frozen(day + timedelta(days=1), time(6, 0))
    assert (await client.get(API + "/health", headers=BROWSER)).status_code == 401


async def test_self_approval_reject_and_revoke(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """자기 요청 자기 승인 불가(문구 그대로), 거절은 사유 필수,
    회수하면 세션이 끝난다"""
    day = past_day()
    frozen(day, time(9, 0))
    both = await make(
        db_session, "both01", "겸직자", ops=["operator", "security_officer"]
    )
    sec1 = await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "both01")).status_code == 200
    me_as_approver = await client.post(
        VENDOR, headers=BROWSER, json=ask(day, both.subject)
    )
    assert me_as_approver.json()["error"]["code"] == "VENDOR_APPROVER_INVALID"
    made = await client.post(VENDOR, headers=BROWSER, json=ask(day, sec1.subject))
    assert made.status_code == 201
    mine = await client.post(
        VENDOR + "/AP-001/approve", headers=BROWSER, json={"version": 1}
    )
    assert mine.status_code == 409
    assert mine.json()["error"] == {
        "code": "VENDOR_SELF_APPROVAL",
        "message": "본인이 요청한 계정은 승인할 수 없습니다. "
        "다른 보안담당자에게 승인을 요청해 주세요.",
        "details": mine.json()["error"]["details"],
        "ref": mine.json()["error"]["ref"],
    }
    second = await client.post(
        VENDOR,
        headers=BROWSER,
        json=ask(day, sec1.subject, ticketRef="SUP-013", allowedMenus=["INCIDENTS"]),
    )
    assert second.status_code == 201

    assert (await login(client, "sec01")).status_code == 200
    no_reason = await client.post(
        VENDOR + "/AP-002/reject", headers=BROWSER, json={"version": 1}
    )
    assert no_reason.status_code == 422
    rejected = await client.post(
        VENDOR + "/AP-002/reject",
        headers=BROWSER,
        json={"version": 1, "reason": "지원 범위 재확인"},
    )
    assert rejected.json()["state"] == "REJECTED"
    ok = await client.post(
        VENDOR + "/AP-001/approve", headers=BROWSER, json={"version": 1}
    )
    cred = ok.json()["credentials"]

    assert (await login(client, "ext-001", cred["password"])).status_code == 200
    token = client.cookies.get(console_sessions.COOKIE)
    assert token
    assert (await client.get(API + "/health", headers=BROWSER)).status_code == 200

    assert (await login(client, "sec01")).status_code == 200
    # 01.01 ⑧ 외부 지원 계정 사용 중
    shown = (await client.get(API + "/overview", headers=BROWSER)).json()
    assert [
        (a["accountRef"], a["ticketRef"], a["affiliation"])
        for a in shown["supportAccounts"]
    ] == [("AP-001", "SUP-012", "AI 엔진사")]
    revoked = await client.post(
        VENDOR + "/AP-001/revoke",
        headers=BROWSER,
        json={"requestId": str(uuid4()), "version": 2},
    )
    assert revoked.status_code == 200 and revoked.json()["state"] == "REVOKED"
    after = (await client.get(API + "/overview", headers=BROWSER)).json()
    assert after["supportAccounts"] == []
    assert len(await events(db_session, "EVT-VENDOR-ACCOUNT-REVOKED")) == 1

    client.cookies.clear()
    client.cookies.set(console_sessions.COOKIE, token)
    assert (await client.get(API + "/health", headers=BROWSER)).status_code == 401
    assert (await login(client, "ext-001", cred["password"])).status_code == 401


async def test_vendor_screen_roles(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """08.06a 머리: 운영자 · 시스템관리자(요청), 보안담당자(승인 · 회수).
    정책관리자는 403"""
    day = past_day()
    frozen(day, time(9, 0))
    await make(db_session, "pol01", "정정책", ops=["policy_manager"])
    await make(db_session, "ops01", "이운영", ops=["operator"])
    sec1 = await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "pol01")).status_code == 200
    assert (await client.get(VENDOR, headers=BROWSER)).status_code == 403
    page = await client.get(HOST + "/console/support/vendor", headers=BROWSER)
    assert page.status_code == 403

    assert (await login(client, "sec01")).status_code == 200
    cannot = await client.post(VENDOR, headers=BROWSER, json=ask(day, sec1.subject))
    assert cannot.status_code == 403
    page = await client.get(HOST + "/console/support/vendor", headers=BROWSER)
    assert page.status_code == 200

    assert (await login(client, "ops01")).status_code == 200
    made = await client.post(VENDOR, headers=BROWSER, json=ask(day, sec1.subject))
    assert made.status_code == 201
    no = await client.post(
        VENDOR + "/AP-001/approve", headers=BROWSER, json={"version": 1}
    )
    assert no.status_code == 403
    no = await client.post(
        VENDOR + "/AP-001/revoke",
        headers=BROWSER,
        json={"requestId": str(uuid4()), "version": 1},
    )
    assert no.status_code == 403
