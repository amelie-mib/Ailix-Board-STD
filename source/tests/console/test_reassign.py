"""ADM 02.06 담당 의료진 재지정 (TEST-ADM-AC-06, 06a, 06b, 06c)"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.main import app
from app.models.audit_events import AuditEvent
from app.models.case_assignments import AssignmentRequest
from app.models.local_account import LocalAccount
from app.models.mediup import Case, CaseState
from app.services.console import accounts
from app.services.mediup import assignment_change
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    clinical_login,
    make,
    manager,
)

ASSIGN = API + "/assignments"


async def audit(db: AsyncSession, event: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


async def new_case(
    db: AsyncSession,
    owner: LocalAccount,
    no: int,
    *,
    receipt: LocalAccount | None = None,
    visit: int | None = None,
) -> Case:
    case = Case(
        public_id="c_" + uuid4().hex,
        display_scope="hospital",
        display_no=no,
        state=CaseState.OPEN,
        channel="upload",
        clinician_ref=accounts.reference(owner),
        receipt_ref=accounts.reference(receipt) if receipt else None,
        created_by_ref=accounts.reference(receipt or owner),
        visit_date=accounts.today() + timedelta(days=visit)
        if visit is not None
        else None,
        idempotency_key=str(uuid4()),
    )
    db.add(case)
    await db.commit()
    return case


async def roster(db: AsyncSession) -> dict[str, LocalAccount]:
    return {
        "kim": await make(
            db, "10231", "김의료", role="clinician", position="SPECIALIST", dept="내과"
        ),
        "park": await make(
            db, "10234", "박의료", role="clinician", position="SPECIALIST", dept="외과"
        ),
        "lee": await make(
            db, "10240", "이내과", role="clinician", position="SPECIALIST", dept="내과"
        ),
        "jung": await make(db, "40115", "정접수", role="intake", dept="진료협력센터"),
    }


def ask(reason: str, wanted: LocalAccount | None = None, memo: str | None = None):
    return {
        "reason": reason,
        "memo": memo,
        "requestedAssigneeRef": wanted.subject if wanted else None,
        "requestId": str(uuid4()),
    }


async def board(client: AsyncClient, kind: str = "REQUEST") -> dict:
    res = await client.get(ASSIGN, headers=BROWSER, params={"type": kind})
    assert res.status_code == 200, res.text
    assert res.headers["cache-control"] == "no-store"
    return res.json()


async def test_clinician_request_appears_and_reject_reaches_the_requester(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-06 · 06a · 06b"""
    people = await roster(db_session)
    own = await new_case(db_session, people["kim"], 28, visit=1)
    delegated = await new_case(
        db_session, people["kim"], 31, receipt=people["jung"], visit=0
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as doctor:
        kim = await clinical_login(doctor, "10231")
        path = HOST + f"/api/v1/cases/{own.public_id}/assignment-request"
        # '본인'(직접 올림) 건은 넘겨받을 의료진이 필수(의료진 03.01 ⑭)
        missing = await doctor.post(path, headers=kim, json=ask("NOT_MY_PATIENT"))
        assert missing.status_code == 422
        assert missing.json()["error"]["code"] == "REQUESTED_ASSIGNEE_REQUIRED"
        sent = await doctor.post(
            path, headers=kim, json=ask("NOT_MY_PATIENT", people["lee"])
        )
        assert sent.status_code == 201 and sent.json()["state"] == "OPEN"
        twice = await doctor.post(
            path, headers=kim, json=ask("NOT_MY_PATIENT", people["lee"])
        )
        assert twice.status_code == 409
        other = await doctor.post(
            HOST + f"/api/v1/cases/{delegated.public_id}/assignment-request",
            headers=kim,
            json=ask("OTHER", memo="외래 일정이 바뀜"),
        )
        assert other.status_code == 201

        await manager(client, db_session)
        listed = await board(client)
        assert listed["counts"] == {
            "requests": 2,
            "todayRequests": 1,
            "pending": 0,
            "suspendedAccounts": 0,
        }
        first, second = listed["items"]
        # 오늘 진료를 맨 위에
        assert first["caseRef"] == delegated.public_id and first["displayNo"] == 31
        assert first["intakeChannel"] == "DELEGATED" and first["unassignAllowed"]
        assert (
            first["memo"] == "외래 일정이 바뀜" and first["requestedAssignee"] is None
        )
        assert second["intakeChannel"] == "SELF"
        assert second["unassignAllowed"] is False
        assert second["currentAssignee"] == {
            "userRef": people["kim"].subject,
            "name": "김의료",
            "dept": "내과",
        }
        assert second["requestedAssignee"]["name"] == "이내과"
        assert second["requestedAssignee"]["available"] is True
        assert "patient" not in str(listed) and "filename" not in str(listed)

        # TEST-ADM-AC-06a: '본인' 건은 API 로도 되돌릴 수 없다
        refused = await client.post(
            ASSIGN + f"/{own.public_id}/unassign",
            headers=BROWSER,
            json={"expectedVersion": second["version"], "requestId": str(uuid4())},
        )
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "UNASSIGN_NOT_ALLOWED"
        assert (await audit(db_session, "ASSIGNEE_UNSET"))[0]["outcome"] == "REFUSED"

        # TEST-ADM-AC-06b: 반려하면 요청한 의료진에게 사유가 보인다
        rejected = await client.post(
            ASSIGN + f"/{own.public_id}/reject",
            headers=BROWSER,
            json={"reason": "진료 일정 확인 후 다시 요청", "requestId": str(uuid4())},
        )
        assert rejected.status_code == 200
        seen = await doctor.get(path, headers=kim)
        assert seen.json()["state"] == "REJECTED"
        assert seen.json()["rejectReason"] == "진료 일정 확인 후 다시 요청"
        assert (await audit(db_session, "ASSIGNEE_CHANGE_REJECTED"))[0][
            "reason"
        ] == "진료 일정 확인 후 다시 요청"
        await db_session.execute(
            update(AssignmentRequest)
            .where(AssignmentRequest.state == "REJECTED")
            .values(decided_at=datetime.now(UTC) - timedelta(days=8))
        )
        await db_session.commit()
        assert (await doctor.get(path, headers=kim)).json() == {"state": None}
        # 같은 건을 다시 요청할 수 있다
        again = await doctor.post(
            path, headers=kim, json=ask("NOT_MY_PATIENT", people["lee"])
        )
        assert again.status_code == 201

        # 요청자가 고른 의료진이 그사이 접근 중지되면 '쓸 수 없음'
        await client.post(
            API + f"/users/{people['lee'].subject}/suspend",
            headers=BROWSER,
            json={"reason": "LEAVE", "requestId": str(uuid4())},
        )
        stale = await board(client)
        target = next(i for i in stale["items"] if i["caseRef"] == own.public_id)
        assert target["requestedAssignee"]["available"] is False

        # 담당 미지정으로 되돌리면 접수한 사람의 문서 접수 현황으로
        unset = await client.post(
            ASSIGN + f"/{delegated.public_id}/unassign",
            headers=BROWSER,
            json={"expectedVersion": first["version"], "requestId": str(uuid4())},
        )
        assert unset.status_code == 200 and unset.json()["shownTo"] == "정접수"
        await db_session.refresh(delegated)
        assert delegated.clinician_ref == assignment_change.released("hospital")
        assert [i["caseRef"] for i in (await board(client))["items"]] == [own.public_id]


async def test_reassign_moves_the_case_and_can_be_undone(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-06c: 재지정 뒤 이전 담당 목록에서 빠지고 새 담당에게 보인다"""
    people = await roster(db_session)
    case = await new_case(
        db_session, people["kim"], 24, receipt=people["jung"], visit=2
    )
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as kim_c,
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as lee_c,
    ):
        kim = await clinical_login(kim_c, "10231")
        lee = await clinical_login(lee_c, "10240")
        sent = await kim_c.post(
            HOST + f"/api/v1/cases/{case.public_id}/assignment-request",
            headers=kim,
            json=ask("OTHER_DOCTOR", people["lee"]),
        )
        assert sent.status_code == 201
        before = await kim_c.get(HOST + "/api/v1/cases", headers=kim)
        assert case.public_id in [i["caseId"] for i in before.json()["items"]]

        await manager(client, db_session)
        row = (await board(client))["items"][0]
        choices = (await client.get(ASSIGN + "/clinicians", headers=BROWSER)).json()
        assert {c["name"] for c in choices["clinicians"]} == {
            "김의료",
            "박의료",
            "이내과",
        }
        body = {
            "newAssigneeRef": people["lee"].subject,
            "expectedVersion": row["version"],
            "requestId": str(uuid4()),
        }
        done = await client.post(
            ASSIGN + f"/{case.public_id}/reassign", headers=BROWSER, json=body
        )
        assert done.status_code == 200, done.text
        result = done.json()
        assert result["newAssignee"] == "이내과" and result["displayNo"] == 24
        assert result["undoUntil"]
        changed = await audit(db_session, "ASSIGNEE_CHANGED")
        assert changed[0]["previous"] == accounts.reference(people["kim"])
        assert changed[0]["assignee"] == accounts.reference(people["lee"])
        assert changed[0]["reason"] == "OTHER_DOCTOR"
        # 같은 건을 두 사람이 처리하면 409
        late = await client.post(
            ASSIGN + f"/{case.public_id}/reassign",
            headers=BROWSER,
            json={**body, "requestId": str(uuid4())},
        )
        assert late.status_code == 409
        assert late.json()["error"]["code"] == "ASSIGNMENT_CHANGED"
        assert (await board(client))["items"] == []

        gone = await kim_c.get(HOST + "/api/v1/cases", headers=kim)
        assert case.public_id not in [i["caseId"] for i in gone.json()["items"]]
        shown = await lee_c.get(HOST + "/api/v1/cases", headers=lee)
        mine = [i for i in shown.json()["items"] if i["caseId"] == case.public_id]
        assert len(mine) == 1
        # 환자 확인 전이라 환자 정보 없이 '환자 확인 필요'
        assert "patient" not in mine[0]
        assert mine[0]["identity"] != "confirmed"

        undone = await client.post(
            ASSIGN + f"/{case.public_id}/undo",
            headers=BROWSER,
            json={"operationId": body["requestId"], "requestId": str(uuid4())},
        )
        assert undone.status_code == 200
        await db_session.refresh(case)
        assert case.clinician_ref == accounts.reference(people["kim"])
        assert [i["caseRef"] for i in (await board(client))["items"]] == [
            case.public_id
        ]

        again = await client.post(
            ASSIGN + f"/{case.public_id}/reassign",
            headers=BROWSER,
            json={
                **body,
                "expectedVersion": case.assignment_revision,
                "requestId": str(uuid4()),
            },
        )
        assert again.status_code == 200
        with patch.object(settings, "mediup_reassign_undo_seconds", 0):
            expired = await client.post(
                ASSIGN + f"/{case.public_id}/undo",
                headers=BROWSER,
                json={
                    "operationId": again.json()["operationId"],
                    "requestId": str(uuid4()),
                },
            )
        assert expired.status_code == 409
        assert expired.json()["error"]["code"] == "UNDO_EXPIRED"


async def test_suspended_clinician_cases_wait_for_reassignment(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    people = await roster(db_session)
    held = [
        await new_case(db_session, people["park"], 40, visit=3),
        await new_case(db_session, people["park"], 41, receipt=people["jung"], visit=0),
    ]
    # 박의료가 보낸 담당 변경 요청은 접근 중지 때 닫힌다
    db_session.add(
        AssignmentRequest(
            id=str(uuid4()),
            tenant="hospital",
            case_id=held[0].id,
            requester_ref=accounts.reference(people["park"]),
            reason="NOT_MY_PATIENT",
            requested_ref=accounts.reference(people["kim"]),
            state="OPEN",
            request_id=str(uuid4()),
            created_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    await manager(client, db_session)
    assert len((await board(client))["items"]) == 1
    empty = await board(client, "REASSIGN_PENDING")
    assert empty["items"] == [] and empty["counts"]["pending"] == 0
    stop = await client.post(
        API + f"/users/{people['park'].subject}/suspend",
        headers=BROWSER,
        json={"reason": "DEPARTURE", "requestId": str(uuid4())},
    )
    assert stop.json()["next"] == "/console/reassign?type=REASSIGN_PENDING"
    assert (await board(client))["items"] == []
    closed = await db_session.scalar(
        select(AssignmentRequest).execution_options(populate_existing=True)
    )
    assert closed is not None and closed.state == "CLOSED"
    waiting = await board(client, "REASSIGN_PENDING")
    assert waiting["counts"]["pending"] == 2
    assert waiting["counts"]["suspendedAccounts"] == 1
    assert [i["displayNo"] for i in waiting["items"]] == [41, 40]
    first = waiting["items"][0]
    assert first["currentAssignee"]["name"] == "박의료"
    assert first["reason"] == "DEPARTURE"
    bad = await client.post(
        ASSIGN + f"/{held[1].public_id}/reassign",
        headers=BROWSER,
        json={
            "newAssigneeRef": people["jung"].subject,
            "expectedVersion": first["version"],
            "requestId": str(uuid4()),
        },
    )
    assert bad.status_code == 422
    moved = await client.post(
        ASSIGN + f"/{held[1].public_id}/reassign",
        headers=BROWSER,
        json={
            "newAssigneeRef": people["kim"].subject,
            "expectedVersion": first["version"],
            "requestId": str(uuid4()),
            "reason": "DEPARTURE_HANDOVER",
        },
    )
    assert moved.status_code == 200
    changed = await audit(db_session, "ASSIGNEE_CHANGED")
    assert changed[-1]["source"] == "REASSIGN_PENDING"
    assert changed[-1]["reason"] == "DEPARTURE_HANDOVER"
    assert changed[-1]["previous"] == assignment_change.held("hospital")
    left = await board(client, "REASSIGN_PENDING")
    assert [i["displayNo"] for i in left["items"]] == [40]

    page = await client.get(HOST + "/console/reassign")
    assert page.status_code == 200 and 'data-screen="reassign"' in page.text
