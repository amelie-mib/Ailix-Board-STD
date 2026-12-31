"""의료진 v2.1.0 기준 부품(00.10 4장 키보드 · 포커스)을 브라우저로 확인한다

서버를 CLINICIAN_UI_PREVIEW=true 로 띄워야 한다. 꺼져 있으면 404 라 건너뛴다.
실행:  E2E_BASE_URL=http://localhost:8000 uv run pytest -m e2e \
       tests/e2e/test_clinician_ui_base.py
"""

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import BASE_URL

URL = BASE_URL + "/mediup/clinician/ui-preview"


@pytest.fixture
def preview(page: Page, console_errors: list[str]) -> Page:
    response = page.goto(URL)
    if response is None or response.status == 404:
        pytest.skip("CLINICIAN_UI_PREVIEW 가 꺼진 서버")
    page.wait_for_selector(".cl-preview")
    return page


def test_no_console_errors(preview: Page, console_errors: list[str]) -> None:
    assert console_errors == []


def test_focus_is_a_ring_not_an_outline(preview: Page) -> None:
    preview.keyboard.press("Tab")
    styles = preview.evaluate(
        "() => { const s = getComputedStyle(document.activeElement);"
        " return [s.outlineStyle, s.boxShadow]; }"
    )
    assert styles[0] == "none"
    assert "5px" in styles[1]


def test_filter_chips_keep_exactly_one_pressed(preview: Page) -> None:
    group = preview.locator("#preview-chips [role=group]")
    chip = group.get_by_role("button", name="요약 완료")
    chip.focus()
    preview.keyboard.press("Space")
    expect(group.locator('[aria-pressed="true"]')).to_have_count(1)
    expect(chip).to_have_attribute("aria-pressed", "true")
    expect(preview.locator("#preview-chip-value")).to_have_text("SUMMARY_READY")
    assert preview.url.split("#")[0] == URL


def test_selectable_row_enter_and_space(preview: Page) -> None:
    rows = preview.locator("#preview-rows .selectable-row")
    rows.nth(1).focus()
    preview.keyboard.press("Enter")
    expect(rows.nth(1)).to_have_attribute("aria-selected", "true")
    expect(preview.locator('#preview-rows [aria-selected="true"]')).to_have_count(1)
    rows.nth(2).focus()
    preview.keyboard.press("Space")
    expect(rows.nth(2)).to_have_attribute("aria-selected", "true")


def test_source_link_marks_current(preview: Page) -> None:
    links = preview.locator("#preview-sources .source-link")
    links.nth(1).click()
    expect(links.nth(1)).to_have_attribute("aria-current", "true")
    expect(preview.locator('#preview-sources [aria-current="true"]')).to_have_count(1)
    expect(links.nth(0)).to_have_attribute("aria-label", "검사결과지 1쪽 원문 열기")


def test_busy_button_keeps_its_name(preview: Page) -> None:
    save = preview.locator("#preview-button .button--primary", has_text="저장")
    save.click()
    expect(save).to_have_attribute("aria-busy", "true")
    expect(save).to_have_text("저장")


def test_expand_button_uses_aria_expanded(preview: Page) -> None:
    toggle = preview.locator("#preview-button [aria-expanded]")
    expect(toggle).to_have_text("전체 추출 결과 보기")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(toggle).to_have_text("전체 추출 결과 접기")
    assert toggle.get_attribute("aria-pressed") is None


def test_row_menu_opens_moves_and_closes(preview: Page) -> None:
    trigger = preview.locator('#preview-rows ~ * [aria-haspopup="menu"]').first
    trigger.focus()
    preview.keyboard.press("Enter")
    expect(trigger).to_have_attribute("aria-expanded", "true")
    items = preview.get_by_role("menuitem")
    expect(items.first).to_be_focused()
    preview.keyboard.press("ArrowDown")
    expect(items.nth(1)).to_be_focused()
    preview.keyboard.press("Escape")
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(trigger).to_be_focused()


def test_dialog_focus_and_escape(preview: Page) -> None:
    opener = preview.get_by_role("button", name="대화상자 열기")
    opener.click()
    dialog = preview.get_by_role("dialog")
    expect(dialog).to_have_attribute("aria-modal", "true")
    expect(dialog.get_by_role("button", name="취소")).to_be_focused()
    assert preview.evaluate("document.querySelector('.cl-header').inert") is True
    preview.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()


def test_states_show_error_reference(preview: Page) -> None:
    preview.locator("#preview-states [role=group]").get_by_role(
        "button", name="error"
    ).click()
    state = preview.locator("#preview-state")
    expect(state.locator("[data-state=error]")).to_have_attribute("role", "alert")
    expect(state).to_contain_text("문의번호 ERR-20261126-0001")
    expect(state.get_by_role("button", name="문의번호 복사")).to_be_visible()


def test_badges_do_not_react(preview: Page) -> None:
    badge = preview.locator(".status-badge").first
    assert badge.evaluate("e => e.tagName") == "SPAN"
    assert badge.evaluate("e => getComputedStyle(e).cursor") == "default"
    assert badge.get_attribute("tabindex") is None
    assert badge.get_attribute("title") is None
