"""의료진 v2.1.0 로그인 · 계정 패널 · 로그아웃(02.01, 02.02, 01.01) 브라우저 확인

합성 의료진 계정 하나가 있어야 한다. 아이디와 비밀번호를 env 로 준다(없으면 건너뜀).
실행:  E2E_BASE_URL=http://localhost:8000 E2E_CLINICIAN_LOGIN=doc01 \
       E2E_CLINICIAN_PASSWORD=<합성 비밀번호> uv run pytest -m e2e \
       tests/e2e/test_clinician_auth.py
"""

import os

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import BASE_URL

LOGIN_URL = BASE_URL + "/mediup/login"
ACCOUNT = os.environ.get("E2E_CLINICIAN_LOGIN", "")
SECRET = os.environ.get("E2E_CLINICIAN_PASSWORD", "")
NOTICE_API = "/api/v1/public/notices/login"


@pytest.fixture
def login_page(page: Page, console_errors: list[str]) -> Page:
    response = page.goto(LOGIN_URL)
    if response is None or response.status == 404:
        pytest.skip("개인 계정 로그인이 꺼진 서버")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    return page


def signed_in(page: Page) -> Page:
    if not ACCOUNT or not SECRET:
        pytest.skip("E2E_CLINICIAN_LOGIN · E2E_CLINICIAN_PASSWORD 없음")
    page.fill("#cl-login-id", ACCOUNT)
    page.fill("#cl-login-password", SECRET)
    page.keyboard.press("Enter")
    page.wait_for_url("**/mediup/cases**")
    page.goto(BASE_URL + "/mediup/unavailable")
    page.wait_for_selector(".cl-unavailable")
    return page


def test_empty_submit_is_blocked(login_page: Page) -> None:
    """02.01 ④: 빈 칸이면 보내지 않고 칸 아래에 알린다"""
    login_page.keyboard.press("Enter")
    expect(login_page.locator("#cl-login-id-error")).to_have_text(
        "아이디를 입력해 주세요."
    )
    expect(login_page.locator("#cl-login-id")).to_have_attribute("aria-invalid", "true")
    expect(login_page).to_have_url(LOGIN_URL)


def test_wrong_password_keeps_id_and_clears_password(login_page: Page) -> None:
    """02.02 ②: 문구 하나, 아이디는 남기고 비밀번호는 비운다"""
    login_page.fill("#cl-login-id", "nobody")
    login_page.fill("#cl-login-password", "wrong synthetic")
    login_page.keyboard.press("Enter")
    expect(login_page.locator("#cl-auth-alert [role=alert]")).to_contain_text(
        "아이디 또는 비밀번호가 맞지 않습니다."
    )
    expect(login_page.locator("#cl-auth-title")).to_have_text(
        "로그인 정보를 확인해 주세요"
    )
    expect(login_page.locator("#cl-login-id")).to_have_value("nobody")
    expect(login_page.locator("#cl-login-password")).to_have_value("")


def test_help_link_expands_in_place(login_page: Page) -> None:
    link = login_page.get_by_role("button", name="로그인 도움말")
    link.click()
    expect(link).to_have_attribute("aria-expanded", "true")
    expect(login_page.locator("#cl-auth-help-text")).to_contain_text("임시 비밀번호")
    link.click()
    expect(link).to_have_attribute("aria-expanded", "false")


def test_account_panel_and_logout(login_page: Page, console_errors: list[str]) -> None:
    """01.01: 헤더 이름으로 패널 열기, Esc 로 닫으면 초점 복귀. 로그아웃 뒤 02.01"""
    page = signed_in(login_page)
    trigger = page.locator("#cl-user")
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#cl-account")).to_contain_text("이름과 소속을 바꾸려면")
    page.keyboard.press("Escape")
    expect(page.locator("#cl-account")).to_be_hidden()
    expect(trigger).to_be_focused()
    page.locator("#cl-logout").click()
    page.wait_for_url("**/mediup/login")
    expect(page.locator("#cl-auth-notice")).to_contain_text("로그아웃되었습니다.")
    status = page.evaluate(
        "fetch('/api/v1/clinician/auth/me', {headers: {'X-MediUp-Session': '1'}})"
        ".then(r => r.status)"
    )
    assert status == 401
    # 허용: 운영콘솔 세션이 아직 만들지 않은 로그인 공지(API-PUB-NOTICE-01),
    # 일부러 부른 로그아웃 뒤 /me 401, 그에 따른 브라우저 자원 오류 문구
    expected = (NOTICE_API, "/api/v1/clinician/auth/me", "Failed to load resource")
    assert [e for e in console_errors if not any(x in e for x in expected)] == []
