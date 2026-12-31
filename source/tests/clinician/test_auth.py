"""의료진 계정과 인증(묶음 2): 01.01, 01.03, 02.01 ~ 02.05, 02.01a

수용 기준: TEST-A26-0201, 0202, 0203, 0203a, 0204, 0205, TEST-AUTH-PW-01,
TEST-UX-ACC-01 · 02, TEST-UX-AUTH-01 · 02, TEST-UX-NAV-01(서버 쪽).
계정과 비밀번호는 모두 합성 값이다.
"""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.account_control import AccountControl
from app.models.audit_events import AuditEvent
from app.models.clinical_session import ClinicalSession
from app.models.console import ConsoleSession
from app.models.local_account import LocalAccount
from app.services.console import settings as hospital
from app.services.mediup import browser_sessions
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    BROWSER,
    HOST,
    ORG,
    PW,
    console_env,
    make,
    setting,
)

AUTH = HOST + "/api/v1/clinician/auth"
NEW_PW = "Blue river 4 Moon"
SECRETS = (PW, NEW_PW, "wrong synthetic")


async def events(db: AsyncSession, name: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == name]


async def no_secret_in_audit(db: AsyncSession) -> None:
    for row in await db.scalars(select(AuditEvent)):
        text = str(row.detail)
        for secret in SECRETS:
            assert secret not in text


async def login(client: AsyncClient, login_id: str, password: str = PW) -> Response:
    return await client.post(
        AUTH + "/login",
        headers=BROWSER,
        json={"loginId": login_id, "password": password},
    )


def tab(res: Response) -> dict[str, str]:
    """로그인 응답의 세션 표지를 붙인 요청 머리"""
    return {**BROWSER, browser_sessions.INSTANCE_HEADER: res.json()["sessionInstance"]}


async def doctor(db: AsyncSession, login_id: str = "doc01", **kw: object) -> None:
    await make(
        db,
        login_id,
        "김의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
        **kw,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------- 02.01 · 02.02


async def test_login_success_goes_to_first_screen(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0201: 로그인 성공은 역할별 첫 화면(03.01), 세션은 HttpOnly 쿠키"""
    await doctor(db_session)
    res = await login(client, "doc01")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["next"] == "/mediup/cases"
    assert body["passwordChangeRequired"] is False
    assert len(body["sessionInstance"]) == 32
    cookie = res.headers["set-cookie"]
    assert browser_sessions.COOKIE in cookie
    assert "HttpOnly" in cookie and "Secure" in cookie
    assert "samesite=strict" in cookie.lower()
    assert res.headers["cache-control"] == "no-store"
    assert await events(db_session, "LOGIN_SUCCESS")
    # 이미 로그인한 브라우저가 02.01 을 열면 화면이 state 를 보고 03.01 로 옮긴다
    state = (await client.get(AUTH + "/state", headers=BROWSER)).json()
    assert state["account"]["kind"] == "clinical"
    assert state["account"]["next"] == "/mediup/cases"
    assert state["account"]["pending"] is False


async def test_empty_or_malformed_form_is_rejected_without_echo(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0201: 빈 칸 제출 차단. 형식 오류 응답에 입력값(비밀번호)이 없다"""
    await doctor(db_session)
    for body in (
        {"loginId": "doc01", "password": ""},
        {"loginId": "", "password": PW},
        {"loginId": "doc01"},
        ["doc01", PW],
    ):
        res = await client.post(AUTH + "/login", headers=BROWSER, json=body)
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "AUTH_FORM"
        assert PW not in res.text
    plain = await client.post(
        AUTH + "/login", headers={"Origin": HOST}, json={"loginId": "doc01"}
    )
    assert plain.status_code in (400, 403)


async def test_wrong_password_and_unknown_id_look_the_same(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0202: 불일치는 계정 존재 여부를 드러내지 않는 한 문구, 남은 횟수 없음"""
    await doctor(db_session)
    wrong = await login(client, "doc01", "wrong synthetic")
    unknown = await login(client, "nobody", "wrong synthetic")
    assert wrong.status_code == unknown.status_code == 401
    a = wrong.json()["error"]
    b = unknown.json()["error"]
    assert a["code"] == b["code"] == "LOGIN_INVALID"
    assert a["message"] == b["message"]
    assert "remaining" not in wrong.text and "attempt" not in wrong.text
    assert browser_sessions.COOKIE not in wrong.cookies
    failed = await events(db_session, "LOGIN_FAILED")
    assert [d["reason"] for d in failed] == ["INVALID"]
    await no_secret_in_audit(db_session)


async def test_lock_after_repeated_failures(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0202: 설치 값(MEDIUP_LOGIN_LOCK_FAILURES)만큼 틀리면 잠김(423).
    잠긴 동안은 맞는 비밀번호도 거부하고 ACCOUNT_LOCKED 를 남긴다"""
    await doctor(db_session)
    for _ in range(settings.mediup_login_lock_failures - 1):
        assert (await login(client, "doc01", "wrong synthetic")).status_code == 401
    last = await login(client, "doc01", "wrong synthetic")
    assert last.status_code == 423
    assert last.json()["error"]["code"] == "ACCOUNT_LOCKED"
    held = await login(client, "doc01")
    assert held.status_code == 423
    assert browser_sessions.COOKIE not in held.cookies
    locked = await events(db_session, "ACCOUNT_LOCKED")
    assert locked and locked[0]["cause"] == "LOGIN"


async def test_forbidden_account_gets_no_session(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-UX-AUTH-01: 권한 없는 계정(회수, 접근 중지, 역할 없음)은 세션 없이 403.
    비밀번호가 틀리면 권한 여부를 알리지 않는다"""
    await make(db_session, "none01", "역할없음")
    await doctor(db_session, "gone01", state="revoked")
    await doctor(db_session, "stop01")
    row = await db_session.scalar(
        select(LocalAccount).where(LocalAccount.login == "stop01")
    )
    assert row is not None
    db_session.add(
        AccountControl(
            subject=f"person:{row.tenant}:{row.subject}",
            suspended=True,
            version=1,
        )
    )
    await db_session.commit()
    for login_id in ("none01", "gone01", "stop01"):
        res = await login(client, login_id)
        assert res.status_code == 403, login_id
        assert res.json()["error"]["code"] == "LOGIN_FORBIDDEN"
        assert browser_sessions.COOKIE not in res.cookies
        wrong = await login(client, login_id, "wrong synthetic")
        assert wrong.json()["error"]["code"] == "LOGIN_INVALID"
    cases = await client.get(HOST + "/api/v1/cases", headers=BROWSER)
    assert cases.status_code == 401


async def test_auth_store_failure_shows_reference(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEST-UX-AUTH-02: 인증 설정을 읽지 못하면 503 과 문의번호. 세션은 만들지 않는다"""
    await doctor(db_session)
    monkeypatch.setattr(settings, "mediup_console_tenant", None)
    res = await login(client, "doc01")
    assert res.status_code == 503
    error = res.json()["error"]
    assert error["code"] == "AUTH_UNAVAILABLE"
    assert error["ref"].startswith("ERR-")
    assert browser_sessions.COOKIE not in res.cookies
    assert PW not in res.text
    # 서버 실패도 LOGIN_FAILED(AUTH_UNAVAILABLE). 계정을 모르므로 익명, 입력값 없음
    logged = await events(db_session, "LOGIN_FAILED")
    assert [e["reason"] for e in logged] == ["AUTH_UNAVAILABLE"]
    assert "doc01" not in str(logged) and PW not in str(logged)


async def test_expired_temporary_password(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0202: 기한 지난 임시 비밀번호는 맞아도 401 TEMP_PASSWORD_EXPIRED"""
    await doctor(db_session, state="temporary")
    await db_session.execute(
        update(LocalAccount)
        .where(LocalAccount.login == "doc01")
        .values(initial_until=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db_session.commit()
    res = await login(client, "doc01")
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "TEMP_PASSWORD_EXPIRED"
    assert browser_sessions.COOKIE not in res.cookies
    assert [d["reason"] for d in await events(db_session, "LOGIN_FAILED")] == [
        "INITIAL_EXPIRED"
    ]


async def test_ops_only_account_gets_console_session(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0204: 운영 전용 계정은 의료진 세션 없이 운영콘솔 첫 화면으로.
    의료진 자료 API 는 열 수 없다"""
    await make(db_session, "admin01", "이운영", ops=["account_manager"])
    res = await login(client, "admin01")
    assert res.status_code == 200
    assert res.json()["next"] == "/console/accounts"
    assert res.json()["sessionInstance"] is None
    assert browser_sessions.COOKIE not in res.cookies
    cases = await client.get(HOST + "/api/v1/cases", headers=BROWSER)
    assert cases.status_code == 401


# ---------------------------------------------------------------- 02.01a


async def first_login(client: AsyncClient, db: AsyncSession) -> Response:
    await doctor(db, state="temporary")
    await db.execute(
        update(LocalAccount)
        .where(LocalAccount.login == "doc01")
        .values(initial_until=datetime.now(UTC) + timedelta(hours=72))
    )
    await db.commit()
    res = await login(client, "doc01")
    assert res.status_code == 200
    assert res.json()["passwordChangeRequired"] is True
    assert res.json()["next"] == "/mediup/password/first"
    return res


async def change(
    client: AsyncClient, headers: dict[str, str], current: str, new: str, query=""
) -> Response:
    return await client.post(
        AUTH + "/password" + query,
        headers=headers,
        json={"currentPassword": current, "newPassword": new, "requestId": "r-1"},
    )


async def test_first_login_blocks_everything_but_password_change(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-AUTH-PW-01: 화면 A 에서는 다른 화면과 자료 API 를 열 수 없다"""
    res = await first_login(client, db_session)
    headers = tab(res)
    cases = await client.get(HOST + "/api/v1/cases", headers=headers)
    assert cases.status_code == 403
    assert cases.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert cases.json()["error"]["details"]["next"] == "/mediup/password/first"
    # 접수 건 · 문서 · 결과 · 계정 정보 자료 API 도 모두 거부(서버 차단)
    case = "/api/v1/cases/00000000-0000-7000-8000-000000000001"
    for path in (
        case,
        case + "/documents",
        case + "/patient",
        case + "/result-history",
        "/api/v1/clinical-account",
    ):
        refused = await client.get(HOST + path, headers=headers)
        assert refused.status_code == 403, path
        assert refused.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED", path
    extend = await client.post(AUTH + "/session/extend", headers=headers)
    assert extend.status_code == 403
    me = await client.get(AUTH + "/me", headers=headers)
    assert me.json()["passwordChangeRequired"] is True
    # 02.01 · 02.01a 화면 B 는 state 의 next 로 화면 A 에 보낸다
    state = (await client.get(AUTH + "/state", headers=BROWSER)).json()
    assert state["account"]["pending"] is True
    assert state["account"]["next"] == "/mediup/password/first"
    screen = await client.get(HOST + "/mediup/password/first")
    assert screen.status_code == 200
    assert 'data-screen="password-first"' in screen.text


async def test_password_rules_are_enforced_by_server(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-AUTH-PW-01: 규칙 위반 · 같은 비밀번호 · 틀린 임시 비밀번호는 서버가 거부"""
    headers = tab(await first_login(client, db_session))
    cases = [
        (PW, "short1a", "POLICY_VIOLATION"),
        (PW, "doc01-Long-pass", "POLICY_VIOLATION"),
        (PW, "Abc-long-words9", "POLICY_VIOLATION"),
        (PW, PW, "REUSED"),
        ("wrong synthetic", NEW_PW, "INVALID_CURRENT"),
    ]
    for current, new, code in cases:
        res = await change(client, headers, current, new)
        assert res.status_code == 422, (new, res.text)
        assert res.json()["error"]["code"] == code
        assert new not in res.text
    failed = await events(db_session, "PASSWORD_CHANGE_FAILED")
    assert [d["reason"] for d in failed] == [c for *_, c in cases]
    assert {d["rule"] for d in failed if "rule" in d} == {
        "LENGTH_OR_KINDS",
        "CONTAINS_LOGIN",
        "SEQUENTIAL",
    }
    await no_secret_in_audit(db_session)


async def test_password_change_ends_old_sessions_and_old_password(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-AUTH-PW-01: 바꾼 뒤 임시 비밀번호로 로그인할 수 없고 이전 세션은 끝난다"""
    first = await first_login(client, db_session)
    old_cookie = client.cookies.get(browser_sessions.COOKIE)
    res = await change(client, tab(first), PW, NEW_PW)
    assert res.status_code == 200, res.text
    assert res.json()["next"] == "/mediup/cases"
    assert res.json()["sessionInstance"] != first.json()["sessionInstance"]
    assert client.cookies.get(browser_sessions.COOKIE) != old_cookie
    stale = await db_session.get(ClinicalSession, browser_sessions.digest(old_cookie))
    assert stale is None
    row = await db_session.scalar(
        select(LocalAccount).where(LocalAccount.login == "doc01")
    )
    assert row is not None and row.state == "active" and row.initial_until is None
    assert [d["mode"] for d in await events(db_session, "PASSWORD_CHANGED")] == [
        "FIRST"
    ]
    client.cookies.clear()
    assert (await login(client, "doc01")).status_code == 401
    again = await login(client, "doc01", NEW_PW)
    assert again.status_code == 200
    assert again.json()["next"] == "/mediup/cases"
    await no_secret_in_audit(db_session)


async def test_self_change_screen_b(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """02.01a 화면 B: 본인 변경은 지금 비밀번호를 확인하고 같은 화면으로 돌아간다"""
    await doctor(db_session)
    headers = tab(await login(client, "doc01"))
    page = await client.get(HOST + "/mediup/password")
    assert page.status_code == 200
    assert 'data-screen="password-self"' in page.text
    state = (await client.get(AUTH + "/state", headers=BROWSER)).json()
    assert state["account"]["home"] == "/mediup/cases"
    assert state["account"]["loginHint"] == "doc01"
    wrong = await change(client, headers, "wrong synthetic", NEW_PW)
    assert wrong.json()["error"]["code"] == "INVALID_CURRENT"
    res = await change(client, headers, PW, NEW_PW)
    assert res.status_code == 200
    assert res.json()["next"] == ""
    assert [d["mode"] for d in await events(db_session, "PASSWORD_CHANGED")] == ["SELF"]


async def test_password_change_from_console(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """운영콘솔 로그인 → 02.01a 화면 A(?from=console) → 운영콘솔 첫 화면.
    주소는 운영콘솔이 보내는 PASSWORD_FIRST 그대로"""
    await make(
        db_session, "admin02", "최운영", ops=["account_manager"], state="temporary"
    )
    await db_session.execute(
        update(LocalAccount)
        .where(LocalAccount.login == "admin02")
        .values(initial_until=datetime.now(UTC) + timedelta(hours=72))
    )
    await db_session.commit()
    res = await login(client, "admin02")
    assert res.json()["next"] == "/mediup/password/first?from=console"
    # 운영콘솔 세션은 ?from=console 일 때만 본다
    plain = (await client.get(AUTH + "/state", headers=BROWSER)).json()
    assert plain["account"] is None
    state = await client.get(AUTH + "/state?from=console", headers=BROWSER)
    assert state.json()["account"] == {
        "kind": "console",
        "pending": True,
        "loginHint": "admin02",
        "home": "/console/accounts",
        "next": "/mediup/password/first?from=console",
    }
    page = await client.get(HOST + "/mediup/password/first?from=console")
    assert page.status_code == 200
    done = await change(client, BROWSER, PW, NEW_PW, "?from=console")
    assert done.status_code == 200, done.text
    assert done.json()["next"] == "/console/accounts"
    consoles = list(await db_session.scalars(select(ConsoleSession)))
    assert len(consoles) == 1


async def test_change_needs_this_tabs_session(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """다른 탭(다른 세션 표지)의 비밀번호 변경 요청은 거부한다"""
    await first_login(client, db_session)
    res = await change(
        client, {**BROWSER, browser_sessions.INSTANCE_HEADER: "0" * 32}, PW, NEW_PW
    )
    assert res.status_code == 401


# ---------------------------------------------------------------- 01.01 · 02.04


async def test_me_is_read_only_account_view(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-UX-ACC-01: 내 계정은 읽기 전용, 일반 의료진은 화면 전환 없음"""
    await doctor(db_session)
    headers = tab(await login(client, "doc01"))
    res = await client.get(AUTH + "/me", headers=headers)
    assert res.status_code == 200
    me = res.json()
    assert me["name"] == "김의료"
    assert me["dept"] == "내과"
    assert me["org"] == "가상대학교병원"
    assert me["role"] == {
        "role": "clinician",
        "position": "SPECIALIST",
        "approve": "yes",
    }
    assert me["idleMinutes"] == settings.mediup_session_idle_minutes
    assert me["canSwitch"] is False
    assert me["warningSeconds"] == 120
    for hidden in ("login", "loginId", "password", "subject", "credential"):
        assert hidden not in me
    # 조회는 세션을 늘리지 않는다
    again = await client.get(AUTH + "/me", headers=headers)
    assert again.json()["sessionExpiresAt"] == me["sessionExpiresAt"]
    switch = await client.post(AUTH + "/switch", headers=headers, json={})
    assert switch.status_code == 403
    assert switch.json()["error"]["code"] == "SWITCH_DISABLED"


async def test_dual_role_switch_follows_hospital_setting(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0204: 겸임 계정 + 병원 설정 03.10 ⑤ '사용'일 때만 운영콘솔 열기.
    목적지는 고정(/console/enter), 화면 값으로 권한을 올릴 수 없다"""
    await doctor(db_session, ops=["account_manager"], dual=True)
    headers = tab(await login(client, "doc01"))
    me = (await client.get(AUTH + "/me", headers=headers)).json()
    assert me["canSwitch"] is False
    await setting(db_session, hospital.SESSION, {"dualRoleConsole": True})
    me = (await client.get(AUTH + "/me", headers=headers)).json()
    assert me["canSwitch"] is True
    res = await client.post(
        AUTH + "/switch",
        headers=headers,
        json={"from": "unavailable", "role": "system_admin", "url": "https://x.test"},
    )
    assert res.status_code == 200
    assert res.json() == {"url": "/console/enter"}
    weird = await client.post(
        AUTH + "/switch", headers=headers, json={"from": "/mediup/cases/123?name=x"}
    )
    assert weird.status_code == 200
    sources = [d["source"] for d in await events(db_session, "EVT-CLN-02.04-SWITCH")]
    assert sources == ["unavailable", ""]
    other = await client.post(
        AUTH + "/switch",
        headers={**BROWSER, browser_sessions.INSTANCE_HEADER: "0" * 32},
        json={},
    )
    assert other.status_code == 401


# ---------------------------------------------------------------- 02.03 · 02.03a


async def test_extend_and_warning_events(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0203a: 경고 표시와 [로그인 유지]는 감사에 남고 만료 시각이 늘어난다"""
    await doctor(db_session)
    headers = tab(await login(client, "doc01"))
    before = (await client.get(AUTH + "/me", headers=headers)).json()
    await db_session.execute(
        update(ClinicalSession).values(
            expires_at=datetime.now(UTC) + timedelta(seconds=90)
        )
    )
    await db_session.commit()
    shown = await client.post(AUTH + "/session/warning", headers=headers)
    assert shown.status_code == 200
    res = await client.post(AUTH + "/session/extend", headers=headers)
    assert res.status_code == 200
    after = datetime.fromisoformat(res.json()["sessionExpiresAt"])
    assert after > datetime.now(UTC) + timedelta(minutes=25)
    assert before["sessionExpiresAt"]
    actions = [d["action"] for d in await events(db_session, "EVT-CLN-02.03a")]
    assert actions == ["SHOWN", "EXTENDED"]
    other = await client.post(
        AUTH + "/session/extend",
        headers={**BROWSER, browser_sessions.INSTANCE_HEADER: "0" * 32},
    )
    assert other.status_code == 401


async def test_expired_session_blocks_data_and_is_recorded(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0203: 만료 뒤 자료 요청 차단, SESSION_EXPIRED 기록, 연장 불가"""
    await doctor(db_session)
    headers = tab(await login(client, "doc01"))
    await db_session.execute(
        update(ClinicalSession).values(
            expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    await db_session.commit()
    cases = await client.get(HOST + "/api/v1/cases", headers=headers)
    assert cases.status_code == 401
    me = await client.get(AUTH + "/me", headers=headers)
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "CLINICAL_SESSION_EXPIRED"
    extend = await client.post(AUTH + "/session/extend", headers=headers)
    assert extend.status_code == 401
    assert len(await events(db_session, "SESSION_EXPIRED")) == 1
    assert list(await db_session.scalars(select(ClinicalSession))) == []
    page = await client.get(HOST + "/mediup/session-expired")
    assert page.status_code == 200
    assert 'data-screen="expired"' in page.text
    # 02.03 은 [다시 로그인] 하나. 아이디와 비밀번호 칸은 02.01 에만 있다
    assert "cl-login-again" in page.text and "<input" not in page.text
    assert "김의료" not in page.text


async def test_logout_paths_end_the_session(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-UX-ACC-02 · TEST-UX-NAV-01: 로그아웃은 서버 세션을 끝내고 이후 요청 거부.
    경로(HEADER · UNSAVED · WARNING)를 LOGOUT 에 남긴다"""
    await doctor(db_session)
    for path in ("HEADER", "UNSAVED", "WARNING"):
        headers = tab(await login(client, "doc01"))
        res = await client.delete(
            AUTH + "/session", headers=headers, params={"path": path}
        )
        assert res.status_code == 200
        assert res.json() == {"next": "/mediup/login"}
        after = await client.get(AUTH + "/me", headers=headers)
        assert after.status_code == 401
        cases = await client.get(HOST + "/api/v1/cases", headers=headers)
        assert cases.status_code == 401
    assert [d["path"] for d in await events(db_session, "LOGOUT")] == [
        "HEADER",
        "UNSAVED",
        "WARNING",
    ]
    assert [d["action"] for d in await events(db_session, "EVT-CLN-02.03a")] == [
        "LOGOUT"
    ]
    bad = await client.delete(AUTH + "/session", headers=BROWSER, params={"path": "X"})
    assert bad.status_code == 422


# ---------------------------------------------------------------- 02.05 · 화면 주소


async def test_unavailable_screen_shows_only_reference(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0205: 02.05 는 문의번호만 싣는다. 이상한 문의번호는 버린다"""
    await doctor(db_session)
    await login(client, "doc01")
    page = await client.get(
        HOST + "/mediup/unavailable", params={"ref": "ERR-AB12CD34"}
    )
    assert page.status_code == 200
    assert 'data-screen="unavailable"' in page.text
    assert '"ref": "ERR-AB12CD34"' in page.text
    assert page.headers["cache-control"] == "no-store"
    odd = await client.get(
        HOST + "/mediup/unavailable", params={"ref": "<script>alert(1)</script>"}
    )
    assert "<script>alert" not in odd.text
    assert '"ref": null' in odd.text


async def test_pages_without_session(client: AsyncClient) -> None:
    """세션 없이: 화면 주소는 빈 껍데기로 열리고(계정 정보 없음), state 는 계정 없음.
    화면이 비밀번호 변경은 02.01, 02.05 는 /me 401 로 02.03 에 보낸다"""
    for path, screen in (
        ("/mediup/login", "login"),
        ("/mediup/password", "password-self"),
        ("/mediup/password/first", "password-first"),
        ("/mediup/unavailable", "unavailable"),
    ):
        res = await client.get(HOST + path)
        assert res.status_code == 200, path
        assert f'data-screen="{screen}"' in res.text
        assert res.headers["cache-control"] == "no-store"
    state = await client.get(AUTH + "/state", headers=BROWSER)
    assert state.json()["account"] is None
    old = await client.get(HOST + "/mediup/local-login", follow_redirects=False)
    assert old.status_code == 308
    assert old.headers["location"] == "/mediup/login"


async def test_login_page_hides_chat_value_when_off(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """02.01 ①: 질문 기능(설치 값 + 03.03)이 꺼지면 '기록에 질문하기' 줄이 없다"""

    async def chat() -> bool:
        res = await client.get(AUTH + "/state", headers=BROWSER)
        return bool(res.json()["chat"])

    page = await client.get(HOST + "/mediup/login")
    assert 'data-value="chat" hidden' in page.text  # 화면이 state 를 보고 연다
    monkeypatch.setattr(settings, "clinician_chat_enabled", False)
    assert await chat() is False
    monkeypatch.setattr(settings, "clinician_chat_enabled", True)
    assert await chat() is True
    await setting(db_session, hospital.REVIEW, {"qaEnabled": False})
    assert await chat() is False


async def test_pages_closed_without_personal_access(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mediup_personal_access", False)
    res = await client.get(HOST + "/mediup/login")
    assert res.status_code == 404


async def test_legacy_login_api_is_gone(client: AsyncClient) -> None:
    """옛 /api/v1/local-clinical-login 은 지웠다(12-14 PO 지시 5번).
    로그인은 API-CLN-01 하나이고, 옛 화면 주소는 02.01 로 넘겨 보낸다"""
    gone = await client.post(
        HOST + "/api/v1/local-clinical-login",
        headers=BROWSER,
        json={"tenant": ORG, "login": "doc01", "password": PW},
    )
    assert gone.status_code in (404, 405)
    moved = await client.get(HOST + "/mediup/local-login?next=x")
    assert moved.status_code == 308
    assert moved.headers["location"] == "/mediup/login?next=x"
