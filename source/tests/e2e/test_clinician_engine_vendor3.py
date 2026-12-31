"""AI 엔진사 3차 회신 의료진 화면(추가 지시 1 ~ 5절)

04.03 화면 F(요약할 내용을 읽지 못함), 04.11 머리 문구와 실패한 쪽 범위, 03.04 모든 값이
빈 경우의 배너. 응답은 합성 접수 건(묶음 4 시드)을 route 로 바꾼 것이다.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from tests.e2e import test_clinician_bundle4 as b4
from tests.e2e.clinician_server import clinician_server

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def server(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, dict[str, str]]]:
    folder = tmp_path_factory.mktemp("clinician_u3")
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
    real = [e for e in errors if not any(a in e for a in b4.ALLOWED)]
    assert not real, real


def empty_content(body: dict[str, Any]) -> None:
    body["noResult"].update(
        reasonCode="EMPTY_CONTENT", category=None, errorCode=None, openable=2
    )
    body["counts"].update(received=2, done=2, failed=0, processing=0)


def test_0403_screen_f_empty_content(page: Page) -> None:
    """V-02 화면 F: 사유 · 둘째 문장 · [문서 목록 열기], 문의번호 · 다시 처리 없음"""
    b4.sign_in(page)
    b4.rewrite(page, empty_content)
    b4.open_summary(page, "no_result")
    card = page.locator(".cl-card")
    expect(card.locator(".cl-card__lead")).to_have_text(
        "문서에서 요약할 내용을 읽지 못했습니다."
    )
    expect(card).to_contain_text(
        "문서의 상태나 형식에 따라 내용을 읽지 못할 수 있습니다. "
        "원문에서 직접 확인해 주세요."
    )
    expect(card).not_to_contain_text("처리 완료 문서의 원문은 문서 목록에서")
    expect(card.get_by_text("처리 내역 보기")).to_be_visible()
    expect(card.locator(".button--primary")).to_have_text("문서 목록 열기")
    expect(card.get_by_role("button", name="다시 처리")).to_have_count(0)
    expect(card).not_to_contain_text("문의번호")
    # 와이어 04.03 F 의 구분은 글자 '|' 가 아니라 세로 선 아이콘('구분')이다
    line = page.locator(".cl-summary__range").first
    expect(line.locator(".meta-text")).to_have_text(["문서 2건", "처리 완료 2건"])
    expect(line.locator(".cl-summary__divider")).to_have_count(1)


def failed_pages(body: dict[str, Any]) -> None:
    for doc in body["docs"]:
        if doc["status"] == "failed":
            doc["failedPages"] = [{"from": 51, "to": 100}]


def test_0411_failed_pages_and_partial_head(page: Page) -> None:
    """V-06: 실패 행 사유 뒤 '(51 ~ 100쪽)', 완료 문서가 있으면 '일부 문서를…'"""
    b4.sign_in(page)
    b4.rewrite(page, failed_pages, "processing")
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'partial')}/failures")
    expect(page.locator(".cl-failures .notice--warning")).to_have_text(
        "일부 문서를 처리하지 못했습니다. 아래 사유에 맞는 방법으로 확인해 주세요."
    )
    expect(page.locator(".cl-failures .notice--error").first).to_contain_text(
        "(51 ~ 100쪽)"
    )


def none_done(body: dict[str, Any]) -> None:
    body["counts"]["done"] = 0


def test_0411_all_failed_head(page: Page) -> None:
    """04.11 머리 문구: 모두 실패면 '문서를 처리하지 못했습니다…'"""
    b4.sign_in(page)
    b4.rewrite(page, none_done, "processing")
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'partial')}/failures")
    expect(page.locator(".cl-failures .notice--warning")).to_have_text(
        "문서를 처리하지 못했습니다. 아래 사유에 맞는 방법으로 확인해 주세요."
    )


def all_empty_identity(page: Page) -> None:
    """V-01: 모든 문서가 이름 · 생년월일까지 빈 읽기(공용 판정 extractStatus empty)"""

    def handle(route: Route) -> None:
        response = route.fetch()
        body = response.json()
        body.update(status="blocked")
        body["patient"].update(name=None, birthDate=None)
        for doc in body["documents"]:
            doc.update(
                identity=None,
                extractStatus="empty",
                patientName=None,
                birthDate=None,
                page=None,
                state="excluded",
            )
        route.fulfill(response=response, json=body)

    page.route(re.compile(r".*/api/v1/cases/[^/]+/identity$"), handle)


def test_0304_all_empty_banner(page: Page) -> None:
    """V-01 03.04: '문서에서 환자 정보와 기록 내용을 읽지 못했습니다.'와 새 본문"""
    b4.sign_in(page)
    all_empty_identity(page)
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'ready')}/reason")
    expect(page.locator(".cl-patient__body .notice")).to_have_text(
        "문서에서 환자 정보와 기록 내용을 읽지 못했습니다."
    )
    expect(page.locator(".cl-patient__body")).to_contain_text(
        "환자를 확인할 수 없어 원문도 열 수 없습니다. "
        "선명하게 스캔한 파일로 새 접수번호로 재접수해 주세요."
    )
