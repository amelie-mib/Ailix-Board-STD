"""02.03a ⑥ [저장 후 로그아웃]: 01.03 없이 바로 저장, 실패하면 경고 창에 머문다.

묶음 4 의 합성 계정과 접수 건(tests/e2e/clinician_seed_bundle4.py)을 쓴다.
실행:  uv run pytest -m e2e tests/e2e/test_clinician_session_save.py
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from tests.e2e import test_clinician_bundle4 as b4
from tests.e2e.clinician_server import clinician_server

pytestmark = pytest.mark.e2e
ALLOWED = (*b4.ALLOWED, "500")
DRAFT = re.compile(r".*/api/v1/clinician/cases/[^/]+/draft(\?.*)?$")


@pytest.fixture(scope="module")
def server(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, dict[str, str]]]:
    folder = tmp_path_factory.mktemp("clinician-session")
    with clinician_server(folder, "tests.e2e.clinician_seed_bundle4") as base:
        refs = json.loads((Path(folder) / "cases.json").read_text("utf-8"))
        yield base, refs


@pytest.fixture
def page(browser: Browser, server: tuple[str, dict[str, str]]) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    tab = context.new_page()
    errors: list[str] = []
    tab.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    tab.on("pageerror", lambda e: errors.append(str(e)))
    tab.server = server  # type: ignore[attr-defined]
    yield tab
    context.close()
    real = [e for e in errors if not any(a in e for a in ALLOWED)]
    assert not real, real


def test_0203a_save_and_logout_saves_directly_and_stays_on_failure(
    page: Page,
) -> None:
    """⑥ 저장 실패면 경고 창에 머물고(01.03 없음), 저장되면 로그아웃해 02.01"""
    page.clock.install()
    b4.sign_in(page)
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'ready')}/review")
    expect(page.locator("h1.cl-review__h1")).to_have_text("검토 초안")
    page.locator(".cl-review__check").first.click()
    expect(page.locator(".cl-review__head")).to_contain_text("저장하지 않은 수정 있음")
    minutes = page.evaluate(
        "async () => (await (await fetch('/api/v1/clinician/auth/me',"
        " {headers: {'X-MediUp-Session': '1'}})).json()).idleMinutes"
    )
    page.clock.fast_forward((int(minutes) * 60 - 115) * 1000)
    dialog = page.get_by_role("alertdialog")
    expect(dialog).to_contain_text("곧 자동 로그아웃됩니다")

    def refuse(route: Route) -> None:
        if route.request.method == "PUT":
            route.fulfill(status=500, json={"error": {"code": "X", "message": ""}})
        else:
            route.fallback()

    page.route(DRAFT, refuse)
    dialog.get_by_role("button", name="저장 후 로그아웃").click()
    expect(dialog).to_contain_text(
        "저장하지 못해 로그아웃하지 않았습니다. 수정 내용은 그대로 있습니다."
    )
    # 01.03 대화상자를 다시 띄우지 않는다
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page).to_have_url(re.compile(r"/review"))
    page.unroute(DRAFT)
    dialog.get_by_role("button", name="저장 후 로그아웃").click()
    page.wait_for_url("**/mediup/login**")
