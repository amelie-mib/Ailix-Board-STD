"""ADM 00.01 운영콘솔 접근 제한과 공통 틀의 권한 검사 (TEST-ADM-SEC-01, SEC-04)"""

from unittest.mock import patch

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.services.console import roles
from app.services.console import settings as hospital
from tests.console.conftest import API, BROWSER, HOST, clinical_login, login, make


async def denied_reasons(db: AsyncSession) -> list[str]:
    rows = await db.scalars(
        select(AuditEvent).where(AuditEvent.entity == "ConsoleAccess")
    )
    return [
        str(r.detail["reason"])
        for r in rows
        if r.detail and r.detail.get("event") == "ADMIN_ACCESS_DENIED"
    ]


async def test_no_session_sends_pages_to_login_and_apis_to_401(
    client: AsyncClient,
) -> None:
    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 303
    assert page.headers["location"].startswith("/console/login")
    api = await client.get(API + "/users", headers=BROWSER)
    assert api.status_code == 401
    assert api.json()["error"]["code"] == "CONSOLE_SESSION_EXPIRED"


async def test_account_without_ops_role_is_refused_by_url_and_api(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SEC-01: 직접 URL과 API 모두 거부, 운영 정보 비노출"""
    await make(
        db_session,
        "10231",
        "김의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
    )
    res = await login(client, "10231")
    assert res.status_code == 200
    assert res.json()["next"] == "/console/denied"

    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 403
    html = page.text
    assert "운영콘솔 접근 제한" in html or "console.denied.title" in html
    assert 'id="console-menu"' not in html
    assert "/console/jobs" not in html and "/console/audit" not in html

    api = await client.get(API + "/users", headers=BROWSER)
    assert api.status_code == 403
    body = api.json()["error"]
    assert body["code"] == "ADMIN_FORBIDDEN"
    assert body["details"] == {"reason": "NO_OPS_ROLE"}
    assert "users" not in api.text and "김의료" not in api.text
    assert "NO_OPS_ROLE" in await denied_reasons(db_session)


async def test_clinical_session_on_console_url_shows_only_the_guide(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await make(
        db_session,
        "10231",
        "김의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
    )
    await clinical_login(client, "10231")
    page = await client.get(HOST + "/console/overview")
    assert page.status_code == 403
    assert 'data-screen="denied"' in page.text
    assert "김의료" in page.text  # 계정 타일은 본인 이름
    assert 'id="console-menu"' not in page.text


async def test_policy_lookup_failure_is_denied_not_allowed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await make(db_session, "admin01", "이운영", ops=["account_manager"])
    assert (await login(client, "admin01")).status_code == 200
    with patch.object(hospital, "applied", side_effect=RuntimeError("down")):
        api = await client.get(API + "/users", headers=BROWSER)
        page = await client.get(HOST + "/console/accounts")
    assert api.status_code == 403
    assert api.json()["error"]["details"] == {"reason": "POLICY_UNAVAILABLE"}
    assert page.status_code == 403 and 'data-policy-failed="true"' in page.text


async def test_role_without_the_menu_gets_403_on_direct_address(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """조회 권한 없는 운영 역할: 메뉴 숨김, 직접 주소 403"""
    await make(db_session, "ops01", "박운영", ops=["operator"])
    assert (await login(client, "ops01")).status_code == 200
    home = await client.get(HOST + "/console/overview")
    assert home.status_code == 200
    assert 'href="/console/accounts"' not in home.text
    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 403 and 'data-screen="forbidden"' in page.text
    api = await client.get(API + "/users", headers=BROWSER)
    assert api.status_code == 403
    assert api.json()["error"]["details"] == {"reason": "ROLE_REQUIRED"}


async def test_suspended_account_is_refused_on_the_next_request(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    from app.models.account_control import AccountControl
    from app.services.console import accounts

    row = await make(db_session, "admin01", "이운영", ops=["account_manager"])
    assert (await login(client, "admin01")).status_code == 200
    assert (await client.get(API + "/users", headers=BROWSER)).status_code == 200
    db_session.add(AccountControl(subject=accounts.reference(row), suspended=True))
    await db_session.commit()
    api = await client.get(API + "/users", headers=BROWSER)
    assert api.status_code == 403
    assert api.json()["error"]["details"] == {"reason": "SUSPENDED"}


async def test_console_session_cannot_open_clinical_record_apis(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SEC-04: 운영콘솔 세션으로는 환자 기록 API 를 열 수 없다"""
    await make(db_session, "admin01", "이운영", ops=["account_manager", "system_admin"])
    assert (await login(client, "admin01")).status_code == 200
    for path in ("/api/v1/cases", "/api/v1/clinical-account"):
        res = await client.get(HOST + path, headers=BROWSER)
        assert res.status_code in (401, 403), path


async def test_console_pages_are_not_cached(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """로그아웃 뒤 뒤로 가기로 콘솔 정보가 보이지 않음(캐시 금지 헤더)"""
    await make(db_session, "admin01", "이운영", ops=["account_manager"])
    assert (await login(client, "admin01")).status_code == 200
    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    out = await client.delete(API + "/session", headers=BROWSER)
    assert out.status_code == 200
    again = await client.get(HOST + "/console/accounts")
    assert again.status_code == 303


def test_menu_follows_the_02_04_role_table() -> None:
    """ADM 02.04 기본 권한과 화면 머리(SCR)의 역할로 메뉴를 거른다"""

    def keys(*ops: str) -> list[str]:
        return [m["key"] for m in roles.menu_for(frozenset(ops))]

    assert keys("operator") == ["overview", "settings", "jobs", "health", "support"]
    assert keys("account_manager") == ["overview", "accounts", "settings"]
    assert keys("policy_manager") == ["overview", "settings", "health"]
    assert keys("security_officer") == [
        "overview",
        "accounts",
        "settings",
        "audit",
        "support",
    ]
    assert keys("system_admin") == [
        "overview",
        "settings",
        "jobs",
        "health",
        "system",
        "support",
    ]
    assert roles.first_screen(frozenset({"policy_manager"})) == "/console/settings"
    assert roles.first_screen(frozenset({"security_officer"})) == "/console/audit"
    assert roles.first_screen(frozenset({"system_admin"})) == "/console/overview"


async def test_security_officer_reads_roles_but_not_the_user_list(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """02.04 머리 '보안담당자(조회)': 계정과 권한 메뉴는 02.04 로, 02.01 은 403"""
    await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "sec01")).json()["next"] == "/console/audit"
    home = await client.get(HOST + "/console/audit")
    assert home.status_code == 200
    assert 'href="/console/roles"' in home.text
    assert 'href="/console/accounts"' not in home.text
    assert (await client.get(HOST + "/console/roles")).status_code == 200
    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 403 and 'data-screen="forbidden"' in page.text
    api = await client.get(API + "/users", headers=BROWSER)
    assert api.json()["error"]["details"] == {"reason": "ROLE_REQUIRED"}
