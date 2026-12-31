"""ADM 03.06 설정 충돌과 적용 실패 · ADM 03.07 설정 버전과 변경 이력

TEST-ADM-POL-05 · TEST-ADM-POL-07 과 Q-75 보완 ① ~ ⑤. 계정은 모두 합성 값이다.
"""

from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import HospitalPolicyState
from app.services.console import history, policy
from app.services.console import settings as hospital
from tests.console.conftest import BROWSER, ORG, login
from tests.console.test_policy import (
    SETTINGS,
    apply_body,
    apply_now,
    apply_service,
    audit,
    people,
    save,
    validate,
    view,
)


async def restore(client: AsyncClient, number: int, expected: int) -> Any:
    return await client.post(
        SETTINGS + "/restore-draft",
        headers=BROWSER,
        json={
            "fromVersion": number,
            "expectedVersion": expected,
            "requestId": str(uuid4()),
        },
    )


async def test_history_lists_versions_and_compares_items(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.07: 이력 행, 상세(저장한 사람), 두 버전 비교, 비교 중 버전이 바뀌면 무효"""
    team = await people(db_session)
    assert (await login(client, "pol01")).status_code == 200
    await save(client, "/session", clinicianIdleMin=40)
    await apply_now(client)
    await save(client, "/session", clinicianIdleMin=50)
    await apply_now(client)

    assert (await login(client, "ops01")).status_code == 200
    listed = (await client.get(SETTINGS + "/history", headers=BROWSER)).json()
    assert listed["current"] == "P-2" and listed["previous"] == "P-1"
    rows = listed["versions"]
    assert [r["version"] for r in rows] == ["P-2", "P-1"]
    assert [r["state"] for r in rows] == ["ACTIVE", "SUPERSEDED"]
    assert rows[0]["areas"] == ["session"] and rows[0]["appliedBy"] == "정정책"
    assert rows[0]["restore"] == "CURRENT" and rows[1]["restore"] == "POSSIBLE"
    assert listed["draft"] is None and listed["can"]["restore"] is False

    shown = (await client.get(SETTINGS + "/history/2", headers=BROWSER)).json()
    assert shown["reason"] == "병원 규정 반영"
    # 영역마다 설정 초안을 저장한 사람과 시각(Q-75 보완 ③)
    assert shown["savers"]["session"]["name"] == team["pol"].display
    assert shown["savers"]["session"]["at"]

    compared = await client.get(
        SETTINGS + "/compare?base=1&target=2&current=2", headers=BROWSER
    )
    assert compared.status_code == 200, compared.text
    assert compared.json()["changes"] == [
        {"area": "session", "key": "clinicianIdleMin", "before": 40, "after": 50}
    ]
    assert await audit(db_session, "EVT-POL-COMPARE")
    # ⑨ 두 버전을 골라 비교: 현재가 아닌 쪽을 기준으로 해도 같은 항목이 반대로 온다
    back = await client.get(
        SETTINGS + "/compare?base=2&target=1&current=2", headers=BROWSER
    )
    assert back.json()["changes"] == [
        {"area": "session", "key": "clinicianIdleMin", "before": 50, "after": 40}
    ]
    # 부분 적용 이력의 대상별 결과(03.05b)로 가는 작업 번호와 상태
    assert all(r["jobId"] and r["jobState"] == "SUCCEEDED" for r in rows)
    stale = await client.get(
        SETTINGS + "/compare?base=1&target=2&current=1", headers=BROWSER
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["message"] == (
        "비교하는 동안 현재 설정이 바뀌었습니다. 다시 비교해 주세요."
    )


async def test_picking_an_old_version_only_makes_a_draft(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-POL-07: 옛 버전을 골라도 바로 복원되지 않는다. 설정 초안 → 03.05"""
    await people(db_session)
    assert (await login(client, "pol01")).status_code == 200
    await save(client, "/session", clinicianIdleMin=40)
    await apply_now(client)
    await save(client, "/session", clinicianIdleMin=50)
    await apply_now(client)

    assert (await login(client, "ops01")).status_code == 200
    assert (await restore(client, 1, 2)).status_code == 403

    assert (await login(client, "pol01")).status_code == 200
    assert (await restore(client, 1, 1)).json()["error"]["code"] == (
        "POLICY_VERSION_CONFLICT"
    )
    assert (await restore(client, 2, 2)).status_code == 422
    res = await restore(client, 1, 2)
    assert res.status_code == 200, res.text
    assert res.json()["areas"] == ["session"]
    # 적용 중인 값은 그대로다
    applied = await hospital.applied(db_session, ORG)
    assert applied.clinician_idle_min == 50
    shown = await view(client, "/apply")
    assert shown["status"] == "DRAFT"
    assert shown["changes"][0]["after"] == 40
    assert await audit(db_session, "EVT-POL-RESTORE-DRAFT")
    listed = (await client.get(SETTINGS + "/history", headers=BROWSER)).json()
    assert listed["draft"]["areas"] == ["session"]

    # 적용 전 설정 초안이 있으면 또 복원할 수 없다(Q-75 보완 ④)
    again = await restore(client, 1, 2)
    assert again.status_code == 409
    error = again.json()["error"]
    assert error["code"] == "DRAFTS_PENDING"
    assert error["details"]["drafts"][0]["area"] == "session"
    assert error["details"]["drafts"][0]["savedBy"] == "정정책"


async def test_conflict_never_overwrites_and_shows_what_happened(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-POL-05 · 보완 ② ⑤: 409 에 지금 버전, 이미 적용된 내 항목, 겹친 항목만"""
    await people(db_session)
    assert (await login(client, "pol01")).status_code == 200
    await save(client, "/session", clinicianIdleMin=40)
    checked = await validate(client)
    # 다른 관리자가 먼저 적용했다. 설정 초안은 기관에 하나라 내 초안도 함께 들어갔다
    await apply_service(db_session, hospital.ACCESS, roleCheck="DENY")
    res = await client.post(
        SETTINGS + "/apply", headers=BROWSER, json=apply_body(checked)
    )
    assert res.status_code == 409
    error = res.json()["error"]
    assert error["code"] == "POLICY_VERSION_CONFLICT"
    assert error["details"]["currentVersion"] == 1
    assert error["details"]["baseVersion"] == 0
    event = (await audit(db_session, "EVT-POL-CONFLICT"))[-1]
    assert event["currentVersion"] == "P-1"
    state = await db_session.get(HospitalPolicyState, ORG)
    await db_session.refresh(state)
    assert state is not None and state.active_version == 1
    applied = await hospital.applied(db_session, ORG)
    assert applied.clinician_idle_min == 40

    shown = await client.get(SETTINGS + "/conflict?base=0", headers=BROWSER)
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert body["status"] == "CONFLICT"
    assert body["baseVersion"] is None and body["currentVersion"] == "P-1"
    assert body["conflicts"] == []
    mine = {(a["area"], a["key"]) for a in body["applied"]}
    assert ("session", "clinicianIdleMin") in mine

    # 겹친 항목: 다른 적용이 바꾼 항목을 내 설정 초안도 바꾸면 그것만 보인다
    await save(client, "/access", roleCheck="ALLOW")
    body = (await client.get(SETTINGS + "/conflict?base=0", headers=BROWSER)).json()
    assert [(c["area"], c["key"]) for c in body["conflicts"]] == [
        ("access", "roleCheck")
    ]
    conflict = body["conflicts"][0]
    assert conflict["mine"] == "ALLOW" and conflict["current"] == "DENY"
    found, later = await history.overlap(
        db_session, ORG, 1, await policy.changes(db_session, ORG)
    )
    assert found == [] and later == []

    assert (await login(client, "ops01")).status_code == 200
    assert (
        await client.get(SETTINGS + "/conflict", headers=BROWSER)
    ).status_code == 403


async def test_apply_screen_names_who_saved_each_draft(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Q-75 보완 ①: 03.05 는 영역마다 저장한 사람과 남의 초안이 섞였는지 보인다"""
    team = await people(db_session)
    await make_second_policy_manager(db_session)
    assert (await login(client, "pol02")).status_code == 200
    await save(client, "/session", clinicianIdleMin=40)
    assert (await login(client, "pol01")).status_code == 200
    shown = await view(client, "/apply")
    assert shown["savers"]["session"]["name"] == "한정책"
    assert shown["savers"]["session"]["mine"] is False
    assert shown["othersIncluded"] is True
    await save(client, "/access", roleCheck="DENY")
    shown = await view(client, "/apply")
    assert shown["savers"]["access"]["mine"] is True
    assert shown["savers"]["access"]["name"] == team["pol"].display
    job = await apply_now(client)
    listed = (await client.get(SETTINGS + "/history/1", headers=BROWSER)).json()
    assert listed["savers"]["session"]["name"] == "한정책"
    assert listed["savers"]["access"]["name"] == "정정책"
    assert job["version"] == "P-1"


async def make_second_policy_manager(db: AsyncSession) -> None:
    from tests.console.conftest import make

    await make(db, "pol02", "한정책", ops=["policy_manager"], dept="의료정보팀")
