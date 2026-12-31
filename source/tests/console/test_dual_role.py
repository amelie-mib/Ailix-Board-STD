"""ADM 00.02 겸임 계정 운영콘솔 진입 확인 (TEST-ADM-SEC-02, SEC-03, SEC-04)"""

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as app_settings
from app.models.audit_events import AuditEvent
from app.models.clinical_session import ClinicalSession
from app.models.console import HospitalSetting
from app.models.local_account import LocalAccount
from app.services.console import sessions
from app.services.console import settings as hospital
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    PW,
    clinical_login,
    login,
    make,
    setting,
)


async def dual(db: AsyncSession, *, allowed: bool = True) -> LocalAccount:
    if allowed:
        await setting(db, hospital.DUAL_ROLE_CONSOLE, True)
    return await make(
        db,
        "10239",
        "이겸임",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
        ops=["account_manager", "security_officer"],
        dual=True,
    )


def reauth(password: str = PW) -> dict:
    return {"password": password, "requestId": str(uuid4())}


async def audit(db: AsyncSession) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail]


async def test_reentry_opens_the_console_without_patient_data(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """성공: 이 탭에서 01.01. 응답에 환자 정보 없음(TEST-ADM-SEC-04)"""
    await dual(db_session)
    await clinical_login(client, "10239")
    page = await client.get(HOST + "/console/enter")
    assert page.status_code == 200 and 'data-screen="enter"' in page.text
    res = await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    assert res.status_code == 200
    body = res.json()
    assert body["next"] == "/console/overview"
    assert body["roles"] == ["account_manager", "security_officer"]
    assert set(body) == {"adminSessionRef", "roles", "expiresAt", "next"}
    assert res.cookies.get(sessions.COOKIE)
    me = (await client.get(API + "/session", headers=BROWSER)).json()
    assert me["canSwitchToClinical"] is True
    events = [d["event"] for d in await audit(db_session) if "event" in d]
    assert "ADMIN_SWITCH_REQUESTED" in events and "REAUTH_SUCCESS" in events
    switched = await client.post(
        API + "/session/switch", headers=BROWSER, json={"requestId": str(uuid4())}
    )
    assert switched.status_code == 200
    assert any(d.get("event") == "WORKSPACE_SWITCH" for d in await audit(db_session))


async def test_wrong_password_shows_one_message_and_keeps_console_closed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SEC-03: 남은 횟수 없음, 운영콘솔 열지 않음.

    재확인 실패도 로그인 실패 횟수에 합쳐 잠금 기준(03.10 ⑥-2, 5회)을 따른다 [제안]
    """
    await dual(db_session)
    await clinical_login(client, "10239")
    for _ in range(5):
        res = await client.post(
            API + "/session/reauth", headers=BROWSER, json=reauth("wrong synthetic")
        )
        assert res.status_code == 401
        error = res.json()["error"]
        assert error["code"] == "REAUTH_FAILED"
        assert error["message"] == "비밀번호가 맞지 않습니다."
        assert not error.get("details")
        assert sessions.COOKIE not in res.cookies
    assert (await client.get(API + "/session", headers=BROWSER)).status_code == 401
    held = await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    assert held.status_code == 423
    assert held.json()["error"]["message"] == (
        "지금은 이 계정으로 로그인할 수 없습니다. 잠시 뒤 다시 시도하거나 "
        "병원 계정 관리자에게 잠금 해제를 요청해 주세요."
    )
    details = await audit(db_session)
    failed = [d for d in details if d.get("event") == "REAUTH_FAILED"]
    assert len(failed) == 6 and all(PW not in str(d) for d in failed)
    assert [d["cause"] for d in details if d.get("event") == "ACCOUNT_LOCKED"] == [
        "REAUTH"
    ]


async def test_reauth_failures_can_be_kept_out_of_the_lock_count(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[제안] 값이라 설치 값으로 끈다(MEDIUP_REAUTH_COUNTS_TOWARD_LOCK)"""
    monkeypatch.setattr(app_settings, "mediup_reauth_counts_toward_lock", False)
    await dual(db_session)
    await clinical_login(client, "10239")
    for _ in range(6):
        res = await client.post(
            API + "/session/reauth", headers=BROWSER, json=reauth("wrong synthetic")
        )
        assert res.status_code == 401
    ok = await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    assert ok.status_code == 200


async def test_switch_disabled_refuses_api_with_403_and_audit(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SEC-02: 전환 허용 꺼짐 → 직접 API 호출 403 과 감사 기록"""
    await dual(db_session, allowed=False)
    await clinical_login(client, "10239")
    res = await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "SWITCH_DISABLED"
    assert any(
        d.get("event") == "ADMIN_ACCESS_DENIED" and d["reason"] == "DUAL_ROLE_DISABLED"
        for d in await audit(db_session)
    )
    page = await client.get(HOST + "/console/enter")
    assert page.status_code == 403 and 'data-screen="denied"' in page.text
    assert "운영 전용 계정으로 로그인해 주세요" in page.text


async def test_setting_turned_off_blocks_the_open_tab_on_next_request(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await dual(db_session)
    await clinical_login(client, "10239")
    assert (
        await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    ).status_code == 200
    assert (await client.get(API + "/users", headers=BROWSER)).status_code == 200
    await db_session.execute(
        delete(HospitalSetting).where(
            HospitalSetting.name == hospital.DUAL_ROLE_CONSOLE
        )
    )
    await db_session.commit()
    res = await client.get(API + "/users", headers=BROWSER)
    assert res.status_code == 403
    assert res.json()["error"]["details"] == {"reason": "DUAL_ROLE_DISABLED"}


async def test_dual_role_cannot_log_in_directly(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """겸임 계정은 의료진 화면의 [운영콘솔 열기](00.02)로만 들어온다"""
    await dual(db_session)
    res = await login(client, "10239")
    assert res.status_code == 200 and res.json()["next"] == "/console/denied"
    api = await client.get(API + "/users", headers=BROWSER)
    assert api.status_code == 403
    assert api.json()["error"]["details"] == {"reason": "DUAL_ROLE_REENTRY"}


async def test_clinical_logout_ends_the_linked_console_session(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await dual(db_session)
    await clinical_login(client, "10239")
    assert (
        await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    ).status_code == 200
    await db_session.execute(delete(ClinicalSession))
    await db_session.commit()
    assert (await client.get(API + "/users", headers=BROWSER)).status_code == 401
    ends = [d for d in await audit(db_session) if d.get("event") == "ADMIN_SESSION_END"]
    assert [d["reason"] for d in ends] == ["CLINICAL_SESSION_ENDED"]


async def test_reentry_without_clinical_session_is_401(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await dual(db_session)
    res = await client.post(API + "/session/reauth", headers=BROWSER, json=reauth())
    assert res.status_code == 401
    page = await client.get(HOST + "/console/enter")
    assert page.status_code == 303


async def test_denied_page_follows_the_hospital_dual_setting(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """00.01 ⑦: 겸임 안내는 병원 설정(03.10 ⑤)을 따른다"""
    await make(db_session, "10231", "김의료", role="clinician", position="SPECIALIST")
    assert (await login(client, "10231")).json()["next"] == "/console/denied"
    off = await client.get(HOST + "/console/denied")
    assert off.status_code == 403
    assert "운영 전용 계정으로 로그인해 주세요" in off.text
    await setting(db_session, hospital.DUAL_ROLE_CONSOLE, True)
    on = await client.get(HOST + "/console/denied")
    assert "새 탭에서 다시 들어와 비밀번호를 확인합니다" in on.text
    assert "운영 전용 계정으로 로그인해 주세요" not in on.text
    assert 'id="console-menu"' not in on.text
