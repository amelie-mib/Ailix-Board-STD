"""ADM 02.03 접근 중지와 로그인 종료 (TEST-ADM-AC-03)"""

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.account_control import AccountControl
from app.models.audit_events import AuditEvent
from app.models.case_assignments import CaseAssignment
from app.models.clinical_session import ClinicalSession
from app.models.console import AccountSupervisor, ConsoleSession
from app.models.local_account import LocalAccount
from app.models.mediup import Case, CaseState
from app.services.console import accounts
from app.services.mediup import assignment_change
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    clinical_login,
    login,
    make,
    manager,
)


async def audit(db: AsyncSession, event: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


async def cases_for(db: AsyncSession, owner: LocalAccount, n: int) -> list[Case]:
    rows = []
    for i in range(n):
        case = Case(
            public_id="c_" + uuid4().hex,
            display_scope="hospital",
            display_no=30 + i,
            state=CaseState.OPEN,
            channel="delegated",
            clinician_ref=accounts.reference(owner),
            idempotency_key=str(uuid4()),
        )
        db.add(case)
        rows.append(case)
    await db.commit()
    return rows


def stop(reason: str = "DEPARTURE") -> dict:
    return {"reason": reason, "requestId": str(uuid4())}


async def test_old_sessions_are_refused_after_access_stop(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-03: 권한 회수 뒤 오래된 세션의 보호 요청 거부"""
    doctor = await make(
        db_session,
        "10234",
        "박의료",
        role="clinician",
        position="SPECIALIST",
        dept="외과",
    )
    clinical = await clinical_login(client, "10234")
    ok = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert ok.status_code == 200
    owned = await cases_for(db_session, doctor, 3)
    other = await make(
        db_session, "ops02", "최운영", ops=["operator"], dept="의료정보팀"
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as second:
        assert (await login(second, "ops02")).status_code == 200
        assert (await second.get(API + "/session", headers=BROWSER)).status_code == 200

        await manager(client, db_session)
        before = await client.get(
            API + f"/users/{doctor.subject}/access-stop", headers=BROWSER
        )
        assert before.status_code == 200
        assert before.headers["cache-control"] == "no-store"
        seen = before.json()
        assert seen["name"] == "박의료" and seen["roleLabel"] == "의료진"
        assert seen["dept"] == "외과" and seen["blocked"] is None
        assert seen["sessions"]["count"] == 1 and seen["pendingCases"] == 3
        assert seen["reasons"] == [
            "DEPARTURE",
            "LEAVE",
            "ROLE_CHANGE",
            "SECURITY",
            "OTHER",
        ]
        # 운영콘솔 응답에는 환자 이름 · 파일명 · 문서 내용이 없다
        assert "patient" not in before.text

        body = stop()
        done = await client.post(
            API + f"/users/{doctor.subject}/suspend", headers=BROWSER, json=body
        )
        assert done.status_code == 200, done.text
        assert done.json() == {
            "sessionsRevoked": 1,
            "pendingCases": 3,
            "superviseesEnded": 0,
            "next": "/console/reassign?type=REASSIGN_PENDING",
        }
        # 오래된 의료진 세션은 다음 보호 요청에서 거부된다
        stale = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
        assert stale.status_code in (401, 403)
        again = await client.post(
            HOST + "/api/v1/clinician/auth/login",
            headers=BROWSER,
            json={"loginId": "10234", "password": "x" * 12},
        )
        assert again.status_code != 200

        ops = await client.post(
            API + f"/users/{other.subject}/suspend", headers=BROWSER, json=stop("LEAVE")
        )
        assert ops.json()["next"] == "/console/accounts"
        refused = await second.get(API + "/session", headers=BROWSER)
        assert refused.status_code == 401

    control = await db_session.get(
        AccountControl, accounts.reference(doctor), populate_existing=True
    )
    assert control is not None and control.suspended and control.reason == "DEPARTURE"
    assert (
        await db_session.scalar(
            select(func.count(ClinicalSession.token_hash)).where(
                ClinicalSession.subject == accounts.reference(doctor)
            )
        )
        == 0
    )
    assert (
        await db_session.scalar(
            select(func.count(ConsoleSession.token_hash)).where(
                ConsoleSession.subject == other.subject
            )
        )
        == 0
    )
    # 접수 건은 지우지 않고 '담당 재지정 대기'로 바뀐다
    for case in owned:
        await db_session.refresh(case)
        assert case.state == CaseState.OPEN
        assert case.clinician_ref == assignment_change.held("hospital")
    moves = list(await db_session.scalars(select(CaseAssignment)))
    assert {m.from_ref for m in moves} == {accounts.reference(doctor)}
    assert {m.to_ref for m in moves} == {None}

    suspended = await audit(db_session, "USER_SUSPENDED")
    assert suspended[0]["reason"] == "DEPARTURE"
    assert suspended[0]["requestId"] == body["requestId"]
    assert suspended[0]["result"]["pendingCases"] == 3
    revoked = await audit(db_session, "SESSION_REVOKED")
    assert [r["count"] for r in revoked] == [1, 1]

    # 같은 요청 ID 를 다시 보내면 처음 결과를 돌려준다
    replay = await client.post(
        API + f"/users/{doctor.subject}/suspend", headers=BROWSER, json=body
    )
    assert replay.status_code == 200 and replay.json()["pendingCases"] == 3
    twice = await client.post(
        API + f"/users/{doctor.subject}/suspend", headers=BROWSER, json=stop()
    )
    assert twice.status_code == 409
    assert twice.json()["error"]["code"] == "ALREADY_SUSPENDED"
    assert len(await audit(db_session, "USER_SUSPENDED")) == 2


async def test_access_stop_guards(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    keeper = await make(db_session, "admin02", "최운영", ops=["account_manager"])
    professor = await make(
        db_session, "10231", "김의료", role="clinician", position="SPECIALIST"
    )
    resident = await make(
        db_session, "20871", "박전공", role="clinician", position="RESIDENT"
    )
    me = await manager(client, db_session)
    db_session.add(
        AccountSupervisor(
            id=str(uuid4()),
            tenant="hospital",
            subject=resident.subject,
            supervisor=professor.subject,
            ends_on=date.today() + timedelta(days=30),
            created_at=keeper.created_at,
            actor="seed",
        )
    )
    await db_session.commit()

    own = await client.get(API + f"/users/{me.subject}/access-stop", headers=BROWSER)
    assert own.json()["blocked"] == "SELF"
    mine = await client.post(
        API + f"/users/{me.subject}/suspend", headers=BROWSER, json=stop()
    )
    assert mine.status_code == 403
    assert mine.json()["error"]["code"] == "SELF_SUSPEND"
    assert mine.json()["error"]["message"] == "본인 계정은 중지할 수 없습니다."

    from app.routers import console_access

    with patch.object(console_access, "other_managers", AsyncMock(return_value=0)):
        last = await client.post(
            API + f"/users/{keeper.subject}/suspend", headers=BROWSER, json=stop()
        )
    assert last.status_code == 409
    assert last.json()["error"]["code"] == "LAST_ACCOUNT_MANAGER"

    bad = await client.post(
        API + f"/users/{professor.subject}/suspend",
        headers=BROWSER,
        json={"reason": "FIRED", "requestId": str(uuid4())},
    )
    assert bad.status_code == 422
    missing = await client.post(
        API + "/users/u_missing/suspend", headers=BROWSER, json=stop()
    )
    assert missing.status_code == 404

    preview = await client.get(
        API + f"/users/{professor.subject}/access-stop", headers=BROWSER
    )
    assert preview.json()["supervisees"] == 1
    done = await client.post(
        API + f"/users/{professor.subject}/suspend", headers=BROWSER, json=stop()
    )
    assert done.json()["superviseesEnded"] == 1
    link = await db_session.scalar(
        select(AccountSupervisor).execution_options(populate_existing=True)
    )
    assert link is not None and link.ended_at is not None
    ended = await audit(db_session, "SUPERVISOR_ENDED")
    assert ended[0]["cause"] == "USER_SUSPENDED"

    page = await client.get(HOST + f"/console/access-stop?user={professor.subject}")
    assert page.status_code == 200 and 'data-screen="access-stop"' in page.text
    assert 'href="/console/accounts"' in page.text

    # 계정관리자가 아니면 화면과 API 모두 막는다
    await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "sec01")).status_code == 200
    denied = await client.post(
        API + f"/users/{resident.subject}/suspend", headers=BROWSER, json=stop()
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["details"] == {"reason": "ROLE_REQUIRED"}
    assert (
        await client.get(HOST + f"/console/access-stop?user={resident.subject}")
    ).status_code == 403
