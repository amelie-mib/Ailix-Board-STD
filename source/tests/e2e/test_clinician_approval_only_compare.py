"""D-018: 승인본만 있을 때 07.03 비교 안내와 [다시 검토하기]. 스스로 띄운 서버로 돈다.

묶음 4 의 합성 계정과 접수 건(tests/e2e/clinician_seed_bundle4.py)을 쓴다.
승인은 화면으로 하고, 새 AI 결과(2번)는 첫 결과를 베낀 합성 행을
시험 DB 에 넣어 만든다.
실행:  uv run pytest -m e2e tests/e2e/test_clinician_approval_only_compare.py
"""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e import test_clinician_bundle4 as b4
from tests.e2e.clinician_server import clinician_server

pytestmark = pytest.mark.e2e
GUIDE = (
    "승인본은 바로 비교할 수 없습니다. "
    "[다시 검토하기]로 새 검토 초안을 만든 뒤 비교해 주세요."
)
NOTHING = "비교할 검토 초안이나 새 AI 결과가 없습니다."


@pytest.fixture(scope="module")
def server(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, dict[str, str], Path]]:
    folder = Path(tmp_path_factory.mktemp("clinician_d018"))
    with clinician_server(folder, "tests.e2e.clinician_seed_bundle4") as base:
        refs = json.loads((folder / "cases.json").read_text("utf-8"))
        yield base, refs, folder


@pytest.fixture
def page(browser: Browser, server: tuple[str, dict[str, str], Path]) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    tab = context.new_page()
    errors: list[str] = []
    tab.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    tab.on("pageerror", lambda e: errors.append(str(e)))
    tab.server = server[:2]  # type: ignore[attr-defined]
    yield tab
    context.close()
    real = [e for e in errors if not any(a in e for a in b4.ALLOWED)]
    assert not real, real


def add_newer_result(folder: Path, ref: str) -> None:
    """합성: 그 접수 건의 첫 AI 결과를 베낀 2번 결과(재처리가 끝난 것과 같다)"""
    with sqlite3.connect(folder / "e2e.db") as con:
        cols = [r[1] for r in con.execute("PRAGMA table_info(summary_revisions)")]
        case_id = con.execute(
            "SELECT id FROM cases WHERE public_id = ?", (ref,)
        ).fetchone()[0]
        if con.execute(
            "SELECT 1 FROM summary_revisions WHERE case_id = ? AND revision_no = 2",
            (case_id,),
        ).fetchone():
            return
        copied = [c for c in cols if c not in ("id", "public_id", "revision_no")]
        names = ", ".join(["public_id", "revision_no", *copied])
        picks = ", ".join(["'rev-d018-2'", "2", *copied])
        con.execute(
            f"INSERT INTO summary_revisions ({names}) SELECT {picks} "  # noqa: S608 — 고정 열 이름
            "FROM summary_revisions WHERE case_id = ? AND revision_no = 1",
            (case_id,),
        )


def test_d018_approval_only_guides_reopen_then_compares(
    page: Page, server: tuple[str, dict[str, str], Path]
) -> None:
    """승인본만 있으면 안내 + [다시 검토하기](07.02). 새 초안을 연 뒤에는 07.03 비교"""
    base, refs, folder = server
    root = f"{base}/mediup/cases/{refs['ready']}"
    b4.sign_in(page)
    page.goto(f"{root}/review")
    page.get_by_role("button", name="초안 승인").click()
    page.get_by_role("dialog").get_by_role("button", name="초안 승인").click()
    page.wait_for_url("**/approvals?seq=1")
    add_newer_result(folder, refs["ready"])

    page.goto(f"{root}/compare?from=reprocess")
    expect(page.get_by_text(GUIDE)).to_be_visible()
    expect(page.get_by_text(NOTHING)).to_have_count(0)
    page.get_by_role("button", name="다시 검토하기").click()
    page.wait_for_url("**/approvals?seq=1")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("승인본을 다시 검토할까요?")
    dialog.get_by_role("button", name="다시 검토하기").click()
    page.wait_for_url("**/review")

    page.goto(f"{root}/compare?from=review")
    expect(page.locator(".cl-compare__cards")).to_be_visible()
    expect(page.get_by_text(GUIDE)).to_have_count(0)
