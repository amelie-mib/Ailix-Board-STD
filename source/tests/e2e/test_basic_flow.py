"""기본 흐름 한 번: 로그인 → 접수 → 환자 확인 → 요약 → 검토 → 승인 → 복사

접수한 파일은 합성 엔진(fake_engine)이 처리한다. 화면 값을 바꿔 치지 않는다. PR 마다
돈다(L1).
"""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.clinician_seed import PASSWORD
from tests.e2e.clinician_server import clinician_server
from tests.e2e.fake_engine import fake_engine
from tests.mediup.engine_result import record
from tests.synthetic_pdf import text_pdf

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("basic-flow")
    with fake_engine(record("합성환자가", "1965-03-12")) as engine:
        extra = {
            "ENGINE_VENDOR_BASE_URL": engine,
            "AGENT_POLL_SECONDS": "0.2",
            "POLL_INTERVAL_SECONDS": "1",
        }
        with clinician_server(folder, "tests.e2e.clinician_seed", extra) as base:
            yield base


@pytest.fixture
def page(browser: Browser, server: str) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server)
    tab = context.new_page()
    errors: list[str] = []
    tab.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    tab.on("pageerror", lambda e: errors.append(str(e)))
    yield tab
    context.close()
    assert not errors, errors


def test_from_login_to_copy(page: Page, server: str, tmp_path: Path) -> None:
    page.goto(server + "/mediup/login")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    page.fill("#cl-login-id", "doc01")
    page.fill("#cl-login-password", PASSWORD)
    page.keyboard.press("Enter")
    page.wait_for_url("**/mediup/cases**")

    page.goto(server + "/mediup/cases/new")
    file = tmp_path / "synthetic_flow.pdf"
    file.write_bytes(text_pdf("synthetic flow 1", "synthetic flow 2"))
    expect(page.locator("#cl-intake-assignee")).to_have_value(re.compile(".+"))
    page.locator(".cl-intake__zone input[type=file]").set_input_files(str(file))
    page.get_by_role("button", name="접수 시작").click()
    expect(page.locator(".cl-intake .notice").first).to_contain_text("접수 완료")

    # 처리가 끝나면 목록의 행동이 환자 확인으로 바뀐다
    row = page.locator("tbody tr", has_text="확인하고 열기")
    page.goto(server + "/mediup/cases")
    expect(row).to_have_count(1, timeout=60_000)
    row.get_by_role("button", name="확인하고 열기").click()
    page.wait_for_url("**/identity**")
    expect(page.locator(".cl-patient__box").first).to_contain_text("합성환자가")
    page.locator("#cl-patient-agree").check()
    page.get_by_role("button", name="환자 확인", exact=True).click()

    page.wait_for_url(re.compile(r".*/mediup/cases/[^/]+/(summary|progress).*"))
    case = page.url.split("/mediup/cases/")[1].split("/")[0]
    page.goto(f"{server}/mediup/cases/{case}/summary")
    expect(page.locator(".cl-summary__text")).to_contain_text("고혈압")

    page.goto(f"{server}/mediup/cases/{case}/review")
    expect(page.locator("h1.cl-review__h1")).to_have_text("검토 초안")
    page.locator(".cl-review__check:not([disabled])").first.click()
    page.get_by_role("button", name="초안 저장").click()
    page.locator(".action-bar").get_by_role("button", name="초안 승인").click()
    page.get_by_role("dialog").get_by_role("button", name="초안 승인").click()
    page.wait_for_url("**/approvals**")

    page.get_by_role("button", name="텍스트 복사").click()
    page.wait_for_function(
        "async () => (await navigator.clipboard.readText()).includes('고혈압')"
    )
