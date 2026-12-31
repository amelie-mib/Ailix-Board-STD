"""의료진 묶음 2(계정과 인증) 화면 확인을 스스로 띄운 서버로 돈다.

미리보기 서버 없이 돈다. 임시 폴더에 SQLite DB 를 만들고 합성 계정을 심은 뒤
작업자 1개, 자동 새로고침 없이 uvicorn 을 띄운다. 엔진(EngineVendor)은 부르지 않는다.

실행:  uv run pytest -m e2e tests/e2e/test_clinician_bundle2.py
"""

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from tests.e2e.clinician_seed import PASSWORD
from tests.e2e.clinician_server import clinician_server

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with clinician_server(tmp_path_factory.mktemp("clinician")) as base:
        yield base


# 공지 API 가 아직 없으면(404) 공지 없이 연다(02.01). 세션 없는 /me 는 401
# 비밀번호 규칙 위반 · 재사용은 422 로 답한다(02.01a)
ALLOWED = (
    "/api/v1/public/notices/login",
    "401",
    "404 (Not Found)",
    "422 (Unprocessable Entity)",
    # DV-B2-13: 공지 요청을 끊어 실패를 만든다
    "net::ERR_FAILED",
)


@pytest.fixture
def page(browser: Browser, server: str) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    tab = context.new_page()
    errors: list[str] = []
    tab.on(
        "console",
        lambda m: errors.append(m.text) if m.type == "error" else None,
    )
    tab.on("pageerror", lambda e: errors.append(str(e)))
    tab.server = server  # type: ignore[attr-defined]
    yield tab
    context.close()
    real = [e for e in errors if not any(a in e for a in ALLOWED)]
    assert not real, real


def base(page: Page) -> str:
    return str(page.server)  # type: ignore[attr-defined]


def sign_in(page: Page, login: str, password: str = PASSWORD) -> None:
    page.goto(base(page) + "/mediup/login")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    page.fill("#cl-login-id", login)
    page.fill("#cl-login-password", password)
    page.keyboard.press("Enter")


# ---------------------------------------------------------------- 02.01 · 02.02


def test_login_screen_waits_for_state_and_shows_chat(page: Page) -> None:
    """02.01: /state 전에는 폼 자리를 비우고, 질문 기능이 켜지면 ① 에 세 줄"""
    held: list[Route] = []
    page.route("**/api/v1/clinician/auth/state*", lambda route: held.append(route))
    with page.expect_request("**/api/v1/clinician/auth/state*"):
        page.goto(base(page) + "/mediup/login")
    expect(page.locator("#cl-auth-box")).to_have_attribute("data-pending", "")
    expect(page.locator("#cl-login-form")).not_to_be_visible()
    assert held, "state 요청이 없음"
    held[0].continue_()
    expect(page.locator("#cl-login-form")).to_be_visible()
    expect(page.locator("#cl-login-id")).to_be_focused()
    expect(page.locator("[data-value=chat]")).to_be_visible()
    expect(page.locator(".cl-auth__org")).to_have_text("가상대학교병원")


def test_wrong_password_keeps_id(page: Page) -> None:
    """02.02 ②: 문구 하나, 아이디는 남기고 비밀번호는 비운다"""
    sign_in(page, "doc02", "wrong synthetic")
    expect(page.locator("#cl-auth-alert [role=alert]")).to_contain_text(
        "아이디 또는 비밀번호가 맞지 않습니다."
    )
    expect(page.locator("#cl-login-id")).to_have_value("doc02")
    expect(page.locator("#cl-login-password")).to_have_value("")


def test_field_hover_border_uses_common_token(page: Page) -> None:
    """00.10 8장(12-14 PO): 입력칸 마우스 올림 테두리 --border-hover #d0d0d7"""
    page.goto(base(page) + "/mediup/login")
    expect(page.locator("#cl-login-id")).to_be_focused()
    # 초점이 없는 칸으로 본다(초점 테두리가 마우스 올림보다 앞선다)
    field = page.locator("#cl-login-password")
    field.hover()
    expect(field).to_have_css("border-top-color", "rgb(208, 208, 215)")


def test_signed_in_browser_skips_login(page: Page) -> None:
    """02.01: 이미 로그인한 브라우저가 로그인 주소를 열면 첫 화면으로"""
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/login")
    page.wait_for_url("**/mediup/cases**")


# ---------------------------------------------------------------- 02.01a


def test_first_login_screen_a(page: Page) -> None:
    """02.01a 화면 A: 다른 화면과 자료 API 는 막히고, 임시 비밀번호와 같은 값은 거부.
    규칙 안내 숫자는 서버 검사와 같은 원본"""
    sign_in(page, "new01")
    page.wait_for_url("**/mediup/password/first")
    expect(page.locator("#cl-password-form")).to_be_visible()
    expect(page.locator(".cl-auth__rule")).to_contain_text("10자 이상")
    expect(page.locator(".cl-auth__rule")).to_contain_text("8자 이상")
    status = page.evaluate(
        "async () => (await fetch('/api/v1/cases',"
        " {headers: {'X-MediUp-Session': '1'}})).status"
    )
    assert status in (401, 403)
    page.goto(base(page) + "/mediup/unavailable")
    page.wait_for_url("**/mediup/password/first")
    links = page.locator("#cl-auth-links").locator("a, button")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("다른 계정으로 로그인")
    page.fill("#cl-pw-current", PASSWORD)
    page.fill("#cl-pw-new", PASSWORD)
    page.fill("#cl-pw-confirm", PASSWORD)
    page.click("#cl-password-form button[type=submit]")
    expect(page.locator("#cl-pw-new-error")).to_have_text(
        "임시 비밀번호와 다른 값으로 정해 주세요."
    )


def test_self_change_screen_b(page: Page) -> None:
    """02.01a 화면 B: [취소하고 돌아가기] 하나, 지금 비밀번호와 같은 값은 거부"""
    sign_in(page, "doc02")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/password?back=/mediup/unavailable")
    expect(page.locator("#cl-password-form")).to_be_visible()
    links = page.locator("#cl-auth-links").locator("a, button")
    expect(links).to_have_count(1)
    expect(links).to_have_accessible_name("취소하고 돌아가기")
    expect(links).to_have_attribute("href", "/mediup/unavailable")
    page.fill("#cl-pw-current", PASSWORD)
    page.fill("#cl-pw-new", PASSWORD)
    page.fill("#cl-pw-confirm", PASSWORD)
    page.click("#cl-password-form button[type=submit]")
    expect(page.locator("#cl-pw-new-error")).to_have_text(
        "지금 비밀번호와 다른 값으로 정해 주세요."
    )


def test_password_screen_without_session_goes_to_login(page: Page) -> None:
    """세션 없이 02.01a 주소: 폼을 보이지 않고 로그인으로"""
    page.goto(base(page) + "/mediup/password")
    page.wait_for_url("**/mediup/login")
    expect(page.locator("#cl-login-form")).to_be_visible()


# ------------------------------------------------------- 01.01 · 02.03a · 02.05


def test_account_panel_and_unavailable(page: Page) -> None:
    """02.05 화면 A 와 01.01: 헤더 이름은 /me 로 채운다.
    패널은 Esc 로 닫히고 초점이 이름 버튼으로 돌아온다"""
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/unavailable?ref=ERR-AB12CD34")
    expect(page.locator("#cl-user-name")).to_have_text("김의료")
    expect(page.locator(".cl-unavailable")).to_contain_text("ERR-AB12CD34")
    page.click("#cl-user")
    expect(page.locator("#cl-account")).to_be_visible()
    expect(page.locator("#cl-account")).to_contain_text("김의료")
    expect(page.locator("#cl-account")).to_contain_text("30분 뒤(병원 설정)")
    page.keyboard.press("Escape")
    expect(page.locator("#cl-account")).to_be_hidden()
    expect(page.locator("#cl-user")).to_be_focused()


def test_session_warning_title_and_keep(page: Page) -> None:
    """02.03a: 만료 120초 전 경고. 제목은 '곧 자동 로그아웃됩니다'.
    Esc 는 로그인 유지"""
    page.clock.install()
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/unavailable")
    expect(page.locator("#cl-user-name")).to_have_text("김의료")
    minutes = page.evaluate(
        "async () => (await (await fetch('/api/v1/clinician/auth/me',"
        " {headers: {'X-MediUp-Session': '1'}})).json()).idleMinutes"
    )
    # 만료 115초 전으로(경고는 120초 전에 뜬다)
    page.clock.fast_forward((int(minutes) * 60 - 115) * 1000)
    dialog = page.get_by_role("alertdialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("곧 자동 로그아웃됩니다")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(r"/mediup/unavailable"))


def test_logout_from_panel(page: Page) -> None:
    """헤더 [로그아웃]: 로그인 화면으로, 뒤로 가도 자료를 보이지 않는다"""
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/unavailable")
    expect(page.locator("#cl-user-name")).to_have_text("김의료")
    page.get_by_role("button", name="로그아웃", exact=True).click()
    page.wait_for_url("**/mediup/login**")
    expect(page.locator("#cl-auth-notice")).to_contain_text("로그아웃")
    page.go_back()
    page.wait_for_load_state("networkidle")
    expect(page.locator("body")).not_to_contain_text("김의료")


def test_intake_account_lands_on_intake(page: Page) -> None:
    """문서접수 계정의 첫 화면은 /mediup/intake(03.02b, 묶음 3). 세션과 권한은 정상"""
    sign_in(page, "int01")
    page.wait_for_url("**/mediup/intake**")
    me = page.evaluate(
        "async () => (await fetch('/api/v1/clinician/auth/me',"
        " {headers: {'X-MediUp-Session': '1'}})).status"
    )
    assert me == 200


# ------------------------------------------------- 12-14 PO 확인 항목(DV-B2)
# 계정 · 시험 값은 합성. 새 비밀번호도 합성 값이다
NEXT = "Synthetic Next 917!"


def test_dv01_wrong_password_moves_focus_and_hides_attempts(page: Page) -> None:
    """DV-B2-01: 초점은 비밀번호 칸, 남은 횟수 · 계정 유무를 드러내지 않는다"""
    sign_in(page, "doc02", "wrong synthetic")
    alert = page.locator("#cl-auth-alert")
    expect(alert).to_contain_text("아이디 또는 비밀번호가 맞지 않습니다.")
    expect(page.locator("#cl-login-password")).to_be_focused()
    expect(alert).not_to_contain_text("남은")
    expect(alert).not_to_contain_text("회")
    sign_in(page, "nobody00", "wrong synthetic")
    expect(alert).to_contain_text("아이디 또는 비밀번호가 맞지 않습니다.")


def test_dv02_help_opens_in_place_by_mouse_and_enter(page: Page) -> None:
    """DV-B2-02: 같은 자리에서 펼침, 이동 · 새 창 없음. 본인 재설정 경로 없음"""
    page.goto(base(page) + "/mediup/login")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    link = page.get_by_role("button", name="로그인 도움말")
    link.click()
    expect(link).to_have_attribute("aria-expanded", "true")
    text = page.locator("#cl-auth-help-text")
    expect(text).to_contain_text("임시 비밀번호")
    expect(text).to_contain_text("병원 계정 관리자")
    link.click()
    expect(link).to_have_attribute("aria-expanded", "false")
    link.focus()
    page.keyboard.press("Enter")
    expect(link).to_have_attribute("aria-expanded", "true")
    expect(page).to_have_url(re.compile(r"/mediup/login$"))
    assert len(page.context.pages) == 1
    expect(page.locator("#cl-auth-box a[href*=reset]")).to_have_count(0)


def test_dv04_05_rules_update_while_typing_then_submit(page: Page) -> None:
    """DV-B2-03 · 04 · 05: 규칙 충족을 글로 보이고, 모두 맞아야 버튼 활성. Enter 로
    제출하면 역할별 첫 화면"""
    sign_in(page, "new02")
    page.wait_for_url("**/mediup/password/first")
    expect(page.locator("#cl-auth-title")).to_have_text("비밀번호 변경")
    submit = page.locator("#cl-password-submit")
    checks = page.locator("#cl-pw-checks")
    expect(submit).to_be_disabled()
    expect(checks).not_to_contain_text("직전")
    # 비어 있을 때는 규칙 안내, 입력하는 동안에는 그 자리에 충족 여부(02.01a ④)
    rule = page.locator("#cl-pw-rule-text")
    expect(rule).to_be_visible()
    expect(checks).to_be_hidden()
    page.fill("#cl-pw-current", PASSWORD)
    page.locator("#cl-pw-new").press_sequentially("Syn")
    expect(checks).to_contain_text("아직 아님")
    expect(rule).to_be_hidden()
    page.fill("#cl-pw-new", NEXT)
    expect(checks).not_to_contain_text("아직 아님")
    page.fill("#cl-pw-confirm", NEXT + "x")
    expect(submit).to_be_disabled()
    page.fill("#cl-pw-confirm", NEXT)
    expect(submit).to_be_enabled()
    page.locator("#cl-pw-confirm").press("Enter")
    page.wait_for_url("**/mediup/cases**")


def test_dv09_10_panel_closes_outside_and_opens_password_b(page: Page) -> None:
    """DV-B2-09 · 10: 바깥 누르기로 닫힘, '비밀번호 변경'은 화면 B, 취소는 출발 화면"""
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/unavailable")
    expect(page.locator("#cl-user-name")).to_have_text("김의료")
    page.click("#cl-user")
    panel = page.locator("#cl-account")
    expect(panel).to_contain_text(
        "이름과 소속을 바꾸려면 병원 계정 관리자에게 요청해 주세요."
    )
    page.mouse.click(700, 860)
    expect(panel).to_be_hidden()
    expect(page).to_have_url(re.compile(r"/mediup/unavailable"))
    page.click("#cl-user")
    panel.get_by_role("link", name="비밀번호 변경").click()
    page.wait_for_url("**/mediup/password?back=*")
    expect(page.locator("#cl-pw-current")).to_be_visible()
    page.get_by_role("link", name="취소하고 돌아가기").click()
    page.wait_for_url("**/mediup/unavailable")


def test_dv11_countdown_and_keep(page: Page) -> None:
    """DV-B2-11: '남은 시간' 값이 1초 단위로 줄고, [로그인 유지]로 연장"""
    page.clock.install()
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/unavailable")
    expect(page.locator("#cl-user-name")).to_have_text("김의료")
    minutes = page.evaluate(
        "async () => (await (await fetch('/api/v1/clinician/auth/me',"
        " {headers: {'X-MediUp-Session': '1'}})).json()).idleMinutes"
    )
    page.clock.fast_forward((int(minutes) * 60 - 115) * 1000)
    dialog = page.get_by_role("alertdialog")
    timer = dialog.locator(".cl-timer")
    expect(timer).to_contain_text("남은 시간")
    before = timer.inner_text()
    page.clock.fast_forward(1000)
    expect(timer).not_to_have_text(before)
    logout = dialog.get_by_role("button", name="지금 로그아웃")
    keep = dialog.get_by_role("button", name="로그인 유지")
    assert logout.bounding_box()["x"] < keep.bounding_box()["x"]  # type: ignore[index]
    keep.click()
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(r"/mediup/unavailable"))


def test_dv12_input_focus_ring(page: Page) -> None:
    """DV-B2-12: 키보드 초점은 버튼과 같은 링(box-shadow), 윤곽선 없음"""
    page.goto(base(page) + "/mediup/login")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    expect(page.locator("#cl-login-id")).to_be_focused()
    page.keyboard.press("Tab")
    field = page.locator("#cl-login-password")
    expect(field).to_be_focused()
    expect(field).to_have_css("outline-style", "none")
    expect(field).to_have_css("box-shadow", re.compile(r"rgb\(255, 255, 255\).*2px"))
    expect(field).not_to_have_css("border-top-color", "rgb(160, 160, 171)")


def test_dv13_login_notice_banner(page: Page) -> None:
    """DV-B2-13: 공지 실패면 배너 자리 없이, 있으면 폼 위 최대 2건

    배너는 제목 · 기간 · 영향 한 줄.
    """
    page.route("**/api/v1/public/notices/login", lambda route: route.abort())
    page.goto(base(page) + "/mediup/login")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    expect(page.locator("#cl-login-form")).to_be_visible()
    expect(page.locator("#cl-auth-notice .notice")).to_have_count(0)
    page.unroute("**/api/v1/public/notices/login")
    items = [
        {
            "title": f"합성 공지 {n}",
            "startAt": "2026-12-15T00:00:00Z",
            "endAt": "2026-12-15T02:00:00Z",
            "impact": "합성 영향",
        }
        for n in (1, 2, 3)
    ]
    page.route(
        "**/api/v1/public/notices/login", lambda route: route.fulfill(json=items)
    )
    page.reload()
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    banners = page.locator("#cl-auth-notice .notice")
    expect(banners).to_have_count(2)
    expect(banners.first).to_contain_text("합성 공지 1")
    expect(banners.first).to_contain_text("합성 영향")
    notice_box = page.locator("#cl-auth-notice").bounding_box()
    form_box = page.locator("#cl-login-form").bounding_box()
    assert notice_box and form_box and notice_box["y"] < form_box["y"]


def test_dv08_open_console_in_new_tab(page: Page) -> None:
    """DV-B2-08: [운영콘솔 열기]는 누르는 즉시 새 탭, 의료진 탭은 그대로.
    병원 설정 03.10 ⑤ 는 서버 시험
    (test_dual_role_switch_follows_hospital_setting)이 보고,
    여기서는 /me · /switch 응답을 바꿔 화면 동작만 본다. 일반 계정은 구역이 없다"""
    sign_in(page, "doc01")
    page.wait_for_url("**/mediup/cases**")
    page.goto(base(page) + "/mediup/unavailable")
    page.click("#cl-user")
    expect(page.locator("#cl-account")).to_contain_text("김의료")
    expect(page.locator("#cl-open-console")).to_have_count(0)

    def me(route: Route) -> None:
        response = route.fetch()
        body = response.json()
        body["canSwitch"] = True
        route.fulfill(response=response, json=body)

    page.route("**/api/v1/clinician/auth/me", me)
    page.route(
        "**/api/v1/clinician/auth/switch",
        lambda route: route.fulfill(json={"url": "/console/enter"}),
    )
    page.reload()
    page.click("#cl-user")
    with page.context.expect_page() as opened:
        page.click("#cl-open-console")
    tab = opened.value
    tab.wait_for_url("**/console/enter**")
    expect(page).to_have_url(re.compile(r"/mediup/unavailable"))
