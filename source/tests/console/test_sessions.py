"""운영콘솔 로그인과 세션 (ADM 00.03, TEST-ADM-SES-01)"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.clinical_session import ClinicalSession
from app.models.console import ConsoleSession
from app.models.local_account import LocalAccount
from app.services.console import sessions
from app.services.console import settings as hospital
from app.services.mediup import local_credentials as local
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


async def events(db: AsyncSession, name: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == name]


async def test_temporary_password_goes_to_clinician_password_change(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AUTH-01: 운영 역할만 있는 계정이 임시 비밀번호로 로그인하면 의료진
    02.01a 화면 A 를 거친 뒤 역할별 첫 화면. 바꾸기 전에는 운영콘솔 화면과 API 차단"""
    row = await make(
        db_session, "admin02", "최운영", ops=["account_manager"], state="temporary"
    )
    row.initial_until = datetime.now(UTC) + timedelta(hours=72)
    await db_session.commit()
    first = await login(client, "admin02")
    assert first.status_code == 200
    assert first.json() == {
        "next": "/mediup/password/first?from=console",
        "passwordChangeRequired": True,
    }
    assert sessions.COOKIE in first.cookies
    # 새 비밀번호를 운영콘솔 로그인으로 받지 않는다(의료진 API-CLN-PW 담당)
    sneaky = await client.post(
        API + "/session",
        headers=BROWSER,
        json={"loginId": "admin02", "password": PW, "newPassword": "x" * 12},
    )
    assert sneaky.status_code == 422
    me = await client.get(API + "/session", headers=BROWSER)
    assert me.status_code == 200
    assert me.json() == {
        "user": {"name": "최운영", "loginId": "admin02"},
        "passwordChangeRequired": True,
        "next": "/mediup/password/first?from=console",
    }
    blocked = await client.get(API + "/users", headers=BROWSER)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert blocked.json()["error"]["details"]["next"] == sessions.password_first()
    screen = await client.get(HOST + "/console/accounts", follow_redirects=False)
    assert screen.status_code == 303
    assert screen.headers["location"] == "/mediup/password/first?from=console"
    # 의료진 02.01a 가 비밀번호를 바꾸면(상태 active) 역할별 첫 화면으로 온다
    await db_session.execute(
        update(LocalAccount)
        .where(LocalAccount.subject == row.subject)
        .values(state="active", initial_until=None)
    )
    await db_session.commit()
    home = await client.get(HOST + "/console", follow_redirects=False)
    assert home.status_code == 303
    assert home.headers["location"] == "/console/accounts"
    me = await client.get(API + "/session", headers=BROWSER)
    assert me.json()["passwordChangeRequired"] is False
    for detail in await events(db_session, "LOGIN_SUCCESS"):
        assert PW not in str(detail)


async def test_expired_temporary_password_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """72시간 지난 임시 비밀번호: 의료진 02.02 '임시 비밀번호 기한 지남'"""
    row = await make(
        db_session, "admin05", "윤운영", ops=["account_manager"], state="temporary"
    )
    row.initial_until = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()
    res = await login(client, "admin05")
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "TEMP_PASSWORD_EXPIRED"
    assert sessions.COOKIE not in res.cookies
    wrong = await login(client, "admin05", "wrong synthetic")
    assert wrong.json()["error"]["code"] == "CONSOLE_LOGIN_FAILED"


async def test_five_wrong_passwords_hold_the_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await make(db_session, "admin01", "이운영", ops=["account_manager"])
    for _ in range(5):
        res = await login(client, "admin01", "wrong synthetic")
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "CONSOLE_LOGIN_FAILED"
    held = await login(client, "admin01")
    assert held.status_code == 423
    assert held.json()["error"]["code"] == "ACCOUNT_LOCKED"
    assert "remaining" not in held.text
    unknown = await login(client, "nobody")
    assert unknown.json()["error"] == {
        **unknown.json()["error"],
        "code": "CONSOLE_LOGIN_FAILED",
    }


async def test_account_panel_reports_hospital_idle_setting(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """00.03: 자동 로그아웃 값이 03.10 ④ 설정값과 같다. 의료진 값(①)보다 길 수 없다"""
    await setting(db_session, hospital.CONSOLE_IDLE, 20)
    await make(
        db_session,
        "admin01",
        "이운영",
        ops=["account_manager", "security_officer"],
        dept="의료정보팀",
    )
    assert (await login(client, "admin01")).status_code == 200
    res = await client.get(API + "/session", headers=BROWSER)
    body = res.json()
    assert res.headers["cache-control"] == "no-store"
    assert body["idleTimeoutMin"] == 20
    assert body["user"] == {
        **body["user"],
        "name": "이운영",
        "org": "가상대학교병원",
        "dept": "의료정보팀",
        "roles": ["account_manager", "security_officer"],
    }
    assert body["warningSeconds"] == 120
    assert body["canSwitchToClinical"] is False
    left = datetime.fromisoformat(body["expiresAt"]) - datetime.now(UTC)
    assert timedelta(minutes=19) < left <= timedelta(minutes=20)
    assert body["menu"] == [
        {"key": "overview", "href": "/console/overview"},
        {"key": "accounts", "href": "/console/accounts"},
        {"key": "settings", "href": "/console/settings"},
        {"key": "audit", "href": "/console/audit"},
        # 보안담당자의 지원과 장애 첫 화면은 08.06a(외부 지원 계정 승인)
        {"key": "support", "href": "/console/support/vendor"},
    ]

    await setting(db_session, hospital.CLINICIAN_IDLE, 10)
    assert (await login(client, "admin01")).status_code == 200
    capped = (await client.get(API + "/session", headers=BROWSER)).json()
    assert capped["idleTimeoutMin"] == 10


async def test_no_answer_to_the_warning_means_401_after_expiry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SES-01"""
    await make(db_session, "admin01", "이운영", ops=["account_manager"])
    assert (await login(client, "admin01")).status_code == 200
    extended = await client.post(API + "/session/extend", headers=BROWSER)
    assert extended.status_code == 200
    assert await events(db_session, "ADMIN_SESSION_EXTENDED")
    await db_session.execute(
        update(ConsoleSession).values(
            expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    await db_session.commit()
    for res in (
        await client.get(API + "/users", headers=BROWSER),
        await client.get(API + "/session", headers=BROWSER),
        await client.post(API + "/session/extend", headers=BROWSER),
    ):
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "CONSOLE_SESSION_EXPIRED"
    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 303 and page.headers["location"] == "/console/login"


async def test_console_logout_ends_only_the_console_session(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await make(
        db_session,
        "10231",
        "김겸임",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
        ops=["account_manager"],
        dual=True,
    )
    await setting(db_session, hospital.DUAL_ROLE_CONSOLE, True)
    headers = await clinical_login(client, "10231")
    entered = await client.post(
        API + "/session/reauth",
        headers=BROWSER,
        json={"password": PW, "requestId": "6f1c2f8e-1c84-4c33-9d42-0e1c1f5f8b10"},
    )
    assert entered.status_code == 200
    out = await client.delete(API + "/session", headers=BROWSER)
    assert out.status_code == 200
    assert await events(db_session, "ADMIN_LOGOUT")
    assert (await client.get(API + "/session", headers=BROWSER)).status_code == 401
    clinical = await client.get(HOST + "/api/v1/clinical-account", headers=headers)
    assert clinical.status_code == 200
    assert await db_session.scalar(select(ClinicalSession.token_hash))


async def test_other_account_goes_to_clinician_login_and_back_to_console(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """00.01 [다른 계정 사용] → 로그아웃 뒤 02.01, 로그인하면 운영콘솔로 돌아온다"""
    await make(
        db_session,
        "10111",
        "박의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
    )
    await make(
        db_session,
        "10231",
        "김겸임",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
        ops=["account_manager"],
        dual=True,
    )
    await setting(db_session, hospital.DUAL_ROLE_CONSOLE, True)
    await clinical_login(client, "10111")
    out = await client.delete(API + "/session?switch=true", headers=BROWSER)
    assert out.status_code == 200
    assert out.json()["next"] == "/mediup/login?from=console"
    # 의료진 세션도 끝나야 02.01 이 앞 계정의 첫 화면으로 되돌리지 않는다
    assert await db_session.scalar(select(ClinicalSession.token_hash)) is None
    assert await events(db_session, "LOGOUT")

    async def sign_in(login_id: str, **extra: object) -> str:
        res = await client.post(
            HOST + "/api/v1/clinician/auth/login",
            headers=BROWSER,
            json={"loginId": login_id, "password": PW, **extra},
        )
        assert res.status_code == 200, res.text
        return str(res.json()["next"])

    assert await sign_in("10231", fromConsole=True) == "/console/enter"
    # 운영 역할이 없으면 운영콘솔로 돌려보내지 않는다
    assert await sign_in("10111", fromConsole=True) == "/mediup/cases"
    # 돌아올 곳은 참 · 거짓만 받는다. 주소를 보내도 따라가지 않는다
    for value in ("https://elsewhere.test", "//elsewhere.test", "true", 1):
        assert await sign_in("10231", fromConsole=value) == "/mediup/cases"
    assert await sign_in("10231", next="//elsewhere.test") == "/mediup/cases"


async def test_login_from_another_site_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await make(db_session, "admin01", "이운영", ops=["account_manager"])
    res = await client.post(
        API + "/session",
        headers={**BROWSER, "Origin": "https://elsewhere.test"},
        json={"loginId": "admin01", "password": PW},
    )
    assert res.status_code == 403
    plain = await client.post(
        API + "/session", json={"loginId": "admin01", "password": PW}
    )
    assert plain.status_code == 403


async def test_password_rule_and_lock_values(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """요청 R-10 · R-04: 비밀번호 규칙, 5회 실패 30분 잠금 [제안], 계정 보안 기록"""
    assert local.password_problem("abcdefgh12", "kim") == "SEQUENTIAL"
    assert local.password_problem("short1!", "kim") == "LENGTH_OR_KINDS"
    assert local.password_problem("onlyletterslong", "kim") == "LENGTH_OR_KINDS"
    assert local.password_problem("Kim.Synth9q", "kim") == "CONTAINS_LOGIN"
    assert local.password_problem("Synth.Pw9q", "kim") is None
    assert local.password_problem("quiet harbor 7x", "kim") is None

    # 비밀번호 변경(PASSWORD_CHANGED · PASSWORD_CHANGE_FAILED)은 의료진 02.01a 가 남긴다
    secret = local.temporary_secret()
    assert len(secret) == 12 and not set(secret) & set("0O1lI")

    await make(db_session, "admin04", "최운영", ops=["account_manager"])
    for _ in range(5):
        await login(client, "admin04", "wrong synthetic")
    [locked] = await events(db_session, "ACCOUNT_LOCKED")
    held = await db_session.scalar(
        select(LocalAccount).where(LocalAccount.login == "admin04")
    )
    await db_session.refresh(held)
    left = held.hold_until.replace(tzinfo=UTC) - datetime.now(UTC)
    assert timedelta(minutes=29) < left <= timedelta(minutes=30)
    assert locked
