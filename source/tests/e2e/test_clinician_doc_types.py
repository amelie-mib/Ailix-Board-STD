"""04.07 원문 칩 4개 · 유형별 묶음 · 미분류 문서 · 유형 안내 팝오버, 메뉴 이름

12-15 22:45 PO, 12-16 00:20 PO(B-1 ~ B-4).

응답은 합성 접수 건(묶음 4 시드)을 route 로 바꾼 것이다. 유형 값과 날짜는 지어낸 것이다.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e import test_clinician_bundle4 as b4
from tests.e2e.clinician_server import clinician_server

pytestmark = pytest.mark.e2e

NAMES = [
    "진료의뢰서",
    "소견서·진단서",
    "외래기록",
    "퇴원요약지",
    "수술기록지",
    "검사결과지",
    "영상판독지",
    "그 밖의 진료기록",
    "요약 제외 문서",
]


@pytest.fixture(scope="module")
def server(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, dict[str, str]]]:
    folder = tmp_path_factory.mktemp("clinician_types")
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


def mixed(body: dict[str, Any]) -> None:
    """유형 6개(목록 밖 값 1건 포함), 외래기록 3건(작성일 섞음), 미분류 3건

    미분류: 처리 중 · 처리 실패(type null)와 유형을 아는 확인 불가 1건씩.
    """
    base = dict(body["items"][0], extract="ok", status="done", openable=True)
    inc = {**base, "scope": "included"}
    body["items"] = [
        {**inc, "docRef": "o1", "type": "outpatient_note", "recordDate": "2026-03-02"},
        {
            **base,
            "docRef": "ot",
            "type": "other",
            "status": "other",
            "scope": "excluded",
        },
        {**inc, "docRef": "o3", "type": "outpatient_note", "recordDate": None},
        {**inc, "docRef": "r1", "type": "referral_letter", "recordDate": "2026-08-21"},
        {**inc, "docRef": "x1", "type": "admin_notice_x", "recordDate": "2026-05-01"},
        {**inc, "docRef": "o2", "type": "outpatient_note", "recordDate": "2026-07-12"},
        {**inc, "docRef": "im", "type": "imaging_report", "recordDate": "2026-07-30"},
        {
            **base,
            "docRef": "f1",
            "fileName": "외부병원_스캔_04.pdf",
            "type": None,
            "pages": 4,
            "status": "failed",
            "openable": False,
            "scope": "unclassified",
        },
        {
            **base,
            "docRef": "pr",
            "fileName": "외부병원_스캔_03.pdf",
            "type": None,
            "pages": 9,
            "status": "processing",
            "openable": False,
            "scope": "unclassified",
        },
        {
            **base,
            "docRef": "uv",
            "fileName": "외부병원_스캔_05.pdf",
            "type": "lab_result",
            "pages": 3,
            "status": "unverified",
            "openable": False,
            "scope": "unclassified",
        },
    ]
    body["counts"] = {"all": 10, "included": 6, "excluded": 1, "unclassified": 3}


def open_documents(page: Page) -> None:
    b4.sign_in(page)
    b4.rewrite(page, mixed, path="documents")
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'ready')}/documents")


def test_0407_chips_groups_and_order(page: Page) -> None:
    """③ 칩 4개(합이 전체), ⑨-1 묶음 순서 · 묶음 안 최신순, ⑪ 미분류 묶음은 맨 끝

    작성일 없는 문서는 그 묶음 맨 아래, 문서가 없는 유형은 묶음 머리를 만들지 않는다.
    문서 줄에는 유형 이름이 없고 묶음 머리에만 있다.
    """
    open_documents(page)
    pane = page.locator("#documents-pane")
    expect(pane.locator(".cl-pane__title")).to_have_text("원문")
    chips = pane.locator(".filter-chip")
    expect(chips).to_have_count(4)
    expect(chips).to_have_text(
        [
            re.compile(r"전체\s*10"),
            re.compile(r"요약 포함\s*6"),
            re.compile(r"요약 제외\s*1"),
            re.compile(r"미분류\s*3"),
        ]
    )
    groups = pane.locator(".cl-docs__group")
    expect(groups).to_have_count(6)
    assert [groups.nth(i).get_attribute("data-type") for i in range(6)] == [
        "referral_letter",
        "outpatient_note",
        "imaging_report",
        "clinical_other",
        "other",
        "unclassified",
    ]
    expect(groups.locator(".cl-docs__group-title")).to_have_text(
        [
            "진료의뢰서 1",
            "외래기록 3",
            "영상판독지 1",
            "그 밖의 진료기록 1",
            "요약 제외 문서 1",
            "미분류 문서 3",
        ]
    )
    # 묶음 머리: 회색 띠, 13px SemiBold, 건수만 Regular
    title = groups.first.locator(".cl-docs__group-title")
    assert title.evaluate("e => getComputedStyle(e).fontSize") == "13px"
    assert title.evaluate("e => getComputedStyle(e).fontWeight") == "600"
    assert title.evaluate("e => getComputedStyle(e).backgroundColor") != (
        "rgba(0, 0, 0, 0)"
    )
    count = title.locator(".cl-docs__group-count")
    assert count.evaluate("e => getComputedStyle(e).fontWeight") == "400"
    file = pane.locator(".cl-docs__row[data-doc='r1'] .cl-docs__file")
    assert file.evaluate("e => getComputedStyle(e).fontWeight") == "600"
    # 문서 줄 둘째 줄은 '작성일 | 쪽'과 상태 배지. 유형 이름은 없다
    rows = pane.locator(".cl-docs__row .cl-docs__meta")
    for i in range(rows.count()):
        text = rows.nth(i).inner_text()
        for name in NAMES:
            assert name not in text, (i, name, text)
    outpatient = pane.locator(
        ".cl-docs__group[data-type='outpatient_note'] .cl-docs__row"
    )
    assert [outpatient.nth(i).get_attribute("data-doc") for i in range(3)] == [
        "o2",
        "o1",
        "o3",
    ]
    expect(outpatient.nth(2)).to_contain_text("작성일 찾지 못함")
    expect(outpatient.nth(0).locator(".cl-docs__meta")).to_contain_text(
        "작성일 2026-07-12"
    )
    # 목록 밖 값은 '그 밖의 진료기록' 묶음에 있고 요약 제외 배지가 없다
    unknown = pane.locator(
        ".cl-docs__group[data-type='clinical_other'] .cl-docs__row[data-doc='x1']"
    )
    expect(unknown).not_to_contain_text("요약 제외")
    # ⑦ 요약 제외 문서 줄: '요약 제외' 배지, 행 끝 '원문 보기'
    other = pane.locator(".cl-docs__row[data-doc='ot']")
    expect(other).to_contain_text("요약 제외")
    expect(other.locator(".row-end")).to_have_text(re.compile(r"^원문 보기"))
    # ⑪ 미분류 문서: 안내 줄, 회색 파일명, 처리 중은 동작 없음
    unclassified = pane.locator(".cl-docs__group[data-type='unclassified']")
    expect(unclassified.locator(".cl-docs__group-note")).to_have_text(
        "처리가 끝나지 않았거나 환자 정보를 찾지 못한 문서입니다. AI 요약과 질문에 "
        "들어가지 않고 원문을 열 수 없습니다."
    )
    processing = unclassified.locator(".cl-docs__row[data-doc='pr']")
    expect(processing.locator(".cl-docs__meta")).to_have_text(
        re.compile(r"9쪽\s*처리 중")
    )
    expect(processing.locator(".row-end")).to_have_count(0)
    expect(processing.locator(".cl-docs__file")).to_have_class(
        re.compile("cl-docs__file--muted")
    )
    failed = unclassified.locator(".cl-docs__row[data-doc='f1']")
    expect(failed.locator(".cl-docs__meta")).to_have_text(
        re.compile(r"4쪽\s*처리 실패")
    )
    expect(failed.locator(".row-end")).to_have_text(re.compile(r"^사유 보기"))
    # 유형을 아는 확인 불가 문서도 검사결과지가 아니라 미분류에 있다
    unverified = unclassified.locator(".cl-docs__row[data-doc='uv']")
    expect(unverified.locator(".cl-docs__meta")).to_have_text(
        re.compile(r"환자 정보 찾지 못함 \| 3쪽\s*찾지 못함")
    )
    expect(unverified.locator(".row-end")).to_have_text(re.compile(r"^사유 보기"))
    expect(pane.locator(".cl-docs__group[data-type='lab_result']")).to_have_count(0)


def processing_panel(body: dict[str, Any]) -> None:
    """04.02a 처리 내역에 미분류 3건을 같은 docRef 로 싣는다"""
    base = dict(body["docs"][0])
    body["docs"] = [
        *body["docs"],
        {
            **base,
            "docRef": "pr",
            "fileName": "외부병원_스캔_03.pdf",
            "status": "processing",
        },
        {
            **base,
            "docRef": "f1",
            "fileName": "외부병원_스캔_04.pdf",
            "status": "failed",
            "failure": "file",
        },
        {
            **base,
            "docRef": "uv",
            "fileName": "외부병원_스캔_05.pdf",
            "status": "unverified",
        },
    ]


def test_0407_view_reason_opens_processing_at_that_document(page: Page) -> None:
    """⑪ '사유 보기 ›'(줄 누르기)는 04.02a 처리 내역을 그 문서 줄에서 연다"""
    open_documents(page)
    b4.rewrite(page, processing_panel, path="processing")
    pane = page.locator("#documents-pane")
    pane.locator(".cl-docs__row[data-doc='uv']").click()
    panel = page.locator("#processing-pane")
    expect(panel).to_be_visible()
    target = panel.locator(".cl-pane__row[data-doc='uv']")
    expect(target).to_be_focused()
    expect(target).to_have_class(re.compile("cl-pane__row--focus"))
    expect(target).to_contain_text("외부병원_스캔_05.pdf")
    page.keyboard.press("Escape")
    expect(page.locator("#documents-pane .cl-docs__row[data-doc='f1']")).to_be_visible()
    page.locator("#documents-pane .cl-docs__row[data-doc='f1']").click()
    expect(panel.locator(".cl-pane__row[data-doc='f1']")).to_be_focused()


def test_0407_processing_document_moves_to_its_group(page: Page) -> None:
    """처리 중 문서는 미분류에 있다가, 처리가 끝난 뒤 다시 열면 그 유형 묶음으로 간다"""
    b4.sign_in(page)
    finished = {"done": False}

    def change(body: dict[str, Any]) -> None:
        mixed(body)
        if finished["done"]:
            row = next(r for r in body["items"] if r["docRef"] == "pr")
            row.update(
                type="operative_note",
                status="done",
                scope="included",
                openable=True,
                recordDate="2026-08-01",
            )
            body["counts"] = {
                "all": 10,
                "included": 7,
                "excluded": 1,
                "unclassified": 2,
            }

    b4.rewrite(page, change, path="documents")
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'ready')}/documents")
    pane = page.locator("#documents-pane")
    expect(
        pane.locator(
            ".cl-docs__group[data-type='unclassified'] .cl-docs__row[data-doc='pr']"
        )
    ).to_be_visible()
    finished["done"] = True
    page.reload()
    expect(
        pane.locator(
            ".cl-docs__group[data-type='operative_note'] .cl-docs__row[data-doc='pr']"
        )
    ).to_be_visible()
    expect(pane.locator(".filter-chip").last).to_have_text(re.compile(r"미분류\s*2"))


def test_0407_chip_sends_scope_and_empty_text(page: Page) -> None:
    """칩은 API-CLN-03 scope 로 묻는다. 결과 없음 문구는 검색어와 기록 기간

    시드 접수 건에는 요약 제외 문서와 미분류 문서가 없어 '요약 제외'는 0건이고
    '미분류' 칩은 없다.
    """
    b4.sign_in(page)
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'ready')}/documents")
    pane = page.locator("#documents-pane")
    expect(pane.locator(".cl-docs__row").first).to_be_visible()
    expect(pane.locator(".filter-chip")).to_have_count(3)
    expect(pane.locator(".filter-chip", has_text="미분류")).to_have_count(0)
    expect(pane.locator(".cl-docs__group[data-type='unclassified']")).to_have_count(0)
    with page.expect_request(re.compile(r".*/documents\?.*scope=EXCLUDED")):
        pane.locator(".filter-chip", has_text="요약 제외").click()
    expect(pane).to_contain_text("조건에 맞는 문서가 없습니다")
    expect(pane).to_contain_text("검색어와 기록 기간을 확인해 주세요.")
    # 건수는 scope 와 관계없이 그대로
    expect(pane.locator(".filter-chip", has_text="전체")).to_contain_text(
        re.compile(r"[1-9]")
    )
    pane.get_by_role("button", name="조건 초기화").click()
    expect(pane.locator(".cl-docs__row").first).to_be_visible()


def test_0407_type_guide_popover(page: Page) -> None:
    """⑩ 화면 F: 9유형 표, [닫기] · Esc · 바깥 누르기로 닫고 초점은 링크로"""
    open_documents(page)
    pane = page.locator("#documents-pane")
    foot = pane.locator(".cl-docs__foot")
    expect(foot).to_contain_text(
        "문서 유형은 AI가 기록을 읽어 분류하며, 병원마다 이름이 다른 문서도 같은 "
        "유형으로 묶습니다."
    )
    link = foot.get_by_role("button", name="유형 안내")
    guide = page.locator("#cl-docs-type-guide")
    expect(guide).to_be_hidden()
    link.click()
    expect(guide).to_be_visible()
    expect(link).to_have_attribute("aria-expanded", "true")
    expect(guide.locator(".cl-type-guide__title")).to_have_text("문서 유형 안내")
    expect(guide.locator("thead th")).to_have_text(
        ["유형", "이 유형에 들어가는 문서", "요약"]
    )
    rows = guide.locator("tbody tr")
    expect(rows.locator("th")).to_have_text(NAMES)
    expect(rows.nth(0)).to_contain_text("요양급여의뢰서, 전원소견서, 진료회송서")
    expect(rows.nth(7)).to_contain_text(
        "입원 경과기록, 응급실 기록, 간호기록, 처방전, 투약 내역"
    )
    expect(rows.locator(".cl-type-guide__use")).to_have_text(["포함"] * 8 + ["제외"])
    expect(guide).to_contain_text(
        "분류가 맞지 않아 보이면 원문을 열어 확인해 주세요. "
        "유형 분류는 바꿀 수 없습니다."
    )
    page.keyboard.press("Escape")
    expect(guide).to_be_hidden()
    expect(link).to_be_focused()
    link.click()
    expect(guide).to_be_visible()
    pane.locator(".cl-pane__title").click()
    expect(guide).to_be_hidden()
    expect(link).to_be_focused()
    link.click()
    guide.get_by_role("button", name="닫기").click()
    expect(guide).to_be_hidden()
    expect(link).to_be_focused()
    expect(link).to_have_attribute("aria-expanded", "false")


def test_menu_names_and_excluded_link(page: Page) -> None:
    """사이드바 열람 · 질문 · 검토, 원문 n건, 기록 질문, 경로 줄 '원문'

    04.01 범위 줄의 예외 링크는 '요약 제외 n건 보기'.
    """
    b4.sign_in(page)

    def excluded(body: dict[str, Any]) -> None:
        body["revision"]["exceptions"] = {
            **(body["revision"].get("exceptions") or {}),
            "excluded": 1,
        }

    b4.rewrite(page, excluded)
    b4.open_summary(page, "ready")
    expect(page.locator(".cl-sidebar__group-title")).to_have_text(
        ["열람", "질문", "검토"]
    )
    docs = page.locator(".cl-sidebar__item[href$='/documents']")
    expect(docs).to_contain_text("원문")
    expect(docs.locator(".cl-sidebar__count")).to_have_text(re.compile(r"^\d+건$"))
    expect(
        page.locator(".cl-sidebar__group[data-group='ask'] .cl-sidebar__item")
    ).to_have_text("기록 질문")
    expect(page.locator(".cl-summary__range")).to_contain_text("요약 제외 1건 보기")
    page.goto(f"{b4.base(page)}/mediup/cases/{b4.ref(page, 'ready')}/documents")
    expect(page.locator("#cl-crumbs li").last).to_have_text("원문")
