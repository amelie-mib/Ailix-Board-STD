"""화면 폭 1280 · 1600 · 1920: 가로로 넘치지 않고 콘솔 오류가 없다(L2, 밤 · 수동)"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.clinician_seed import PASSWORD
from tests.e2e.clinician_server import clinician_server
from tests.e2e.console_seed import LOGIN

pytestmark = pytest.mark.e2e
WIDTHS = [(1280, 800), (1600, 900), (1920, 1080)]
CASE_SCREENS = ["summary", "documents", "review", "history"]
CLINICIAN = ["cases", "cases/new"]
CONSOLE = [
    "overview", "alerts", "usage", "accounts", "accounts/new", "roles",
    "access-stop", "reassign", "settings", "apply", "history", "intake", "folders",
    "retention", "retention/edit", "deletions", "jobs", "queue", "errors", "health",
    "health/detail", "health/alerts", "health/license", "audit", "audit/export",
    "system/backups", "system/backups/policy", "system/restore", "system/update",
    "system/setup", "support", "support/new", "support/bundles", "support/vendor",
    "support/notices",
]  # fmt: skip


@pytest.fixture(scope="module")
def clinician(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, dict[str, str]]]:
    folder = tmp_path_factory.mktemp("widths-clinician")
    with clinician_server(folder, "tests.e2e.clinician_seed_bundle4") as base:
        yield base, json.loads((Path(folder) / "cases.json").read_text("utf-8"))


@pytest.fixture(scope="module")
def console(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("widths-console")
    with clinician_server(folder, "tests.e2e.console_seed") as base:
        yield base


def check(page: Page, url: str) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    expect(page.locator("h1").first).to_be_visible()
    page.wait_for_load_state("networkidle")
    extra = page.evaluate(
        "() => { const root = document.documentElement;"
        " return root.scrollWidth - root.clientWidth; }"
    )
    page.close()
    assert not errors, errors
    assert extra <= 0, f"가로로 {extra}px 넘침"


@pytest.mark.parametrize(("width", "height"), WIDTHS)
def test_clinician_screens_fit(
    browser: Browser,
    clinician: tuple[str, dict[str, str]],
    width: int,
    height: int,
    subtests: pytest.Subtests,
) -> None:
    base, refs = clinician
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.goto(base + "/mediup/login")
    page.wait_for_selector("#cl-auth-box:not([data-pending])")
    page.fill("#cl-login-id", "doc01")
    page.fill("#cl-login-password", PASSWORD)
    page.keyboard.press("Enter")
    page.wait_for_url("**/mediup/cases**")
    paths = CLINICIAN + [f"cases/{refs['ready']}/{name}" for name in CASE_SCREENS]
    for path in paths:
        with subtests.test(path=path.replace(refs["ready"], "…"), width=width):
            check(context.new_page(), f"{base}/mediup/{path}")
    context.close()


@pytest.mark.parametrize(("width", "height"), WIDTHS)
def test_console_screens_fit(
    browser: Browser, console: str, width: int, height: int, subtests: pytest.Subtests
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.goto(console + "/console/login")
    page.fill("[name=loginId]", LOGIN)
    page.fill("[name=password]", PASSWORD)
    page.keyboard.press("Enter")
    page.wait_for_url(lambda url: "/console/login" not in url)
    for path in CONSOLE:
        with subtests.test(path=path, width=width):
            check(context.new_page(), f"{console}/console/{path}")
    context.close()
