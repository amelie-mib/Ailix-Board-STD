"""00.10 기준 자동 검사

대상: 의료진 서비스 v2.1.0 코드(app/static/{js,css}/clinician*, clinician.html).

CI 에는 브라우저와 Node 가 없어 정적 검사로 막는다. 키보드 · 포커스 동작은
tests/e2e/test_clinician_ui_base.py 가 브라우저로 확인한다.
번호는 docs/spec/MA_v2.1.0_UI_기준_00.10.md 5장 '금지(검사 규칙)'.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
SPEC = ROOT / "docs/spec/MA_v2.1.0_UI_기준_00.10.md"
CSS = APP / "static/css/clinician.css"
TOKENS = APP / "static/css/tokens.css"
JS_DIR = APP / "static/js/clinician"
UI_JS = JS_DIR / "ui.js"
TEMPLATE = APP / "templates/clinician.html"
KO = APP / "i18n/ko.json"


def _strip_js_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$|(?<=[;{}),])\s*//.*$", "", text)


def _strip_css_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _css_rules(text: str) -> list[tuple[str, str]]:
    """(선택자, 선언) 목록. @keyframes · @media 안쪽도 펼친다"""
    text = _strip_css_comments(text)
    rules: list[tuple[str, str]] = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
        selector = match.group(1).strip()
        selector = re.sub(r"^@[^{]*\{", "", selector).strip()
        rules.append((selector, match.group(2)))
    return rules


def _js_sources() -> dict[Path, str]:
    return {
        p: _strip_js_comments(p.read_text(encoding="utf-8"))
        for p in JS_DIR.rglob("*.js")
    }


def _function_body(text: str, name: str) -> str:
    start = text.index(f"export function {name}(")
    depth = 0
    for i in range(text.index("{", start), len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(name)


def _catalog() -> dict[str, str]:
    data: dict[str, str] = json.loads(KO.read_text(encoding="utf-8"))
    return data


# ---------------------------------------------------------------- 6장 토큰


def _spec_tokens() -> dict[str, str]:
    text = SPEC.read_text(encoding="utf-8")
    block = text[text.index(":root {") : text.index("}", text.index(":root {"))]
    return dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", block))


def _cl_tokens() -> dict[str, str]:
    text = _strip_css_comments(TOKENS.read_text(encoding="utf-8"))
    start = text.index(".cl {")
    block = text[start : text.index("}", start)]
    return {k: v.strip() for k, v in re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", block)}


# 브랜드에 따라 바뀌는 값. 00.10 값은 대체값으로 남긴다
# (docs/open-questions-clinician.md 브랜드 가안)
BRANDED = {
    "--brand-primary",
    "--brand-primary-dark",
    "--brand-primary-active",
    "--brand-primary-soft",
    "--text-link",
    "--text-link-hover",
    "--focus-ring",
}


def test_every_00_10_token_is_defined_with_its_value() -> None:
    spec, ours = _spec_tokens(), _cl_tokens()
    assert len(spec) >= 35
    for name, value in spec.items():
        if name.startswith("--brand-primary") and name != "--brand-primary-soft-fg":
            assert f"--cl-{name[2:]}" in ours, name
            continue
        assert name in ours, name
        if name in BRANDED:
            assert (
                value.split()[-1].rstrip(";") in ours[name] or "#5b52ff" in ours[name]
            ), name
        else:
            assert ours[name] == value.strip(), name


def test_line_breaks_follow_00_01() -> None:
    rules = dict(_css_rules(CSS.read_text(encoding="utf-8")))
    body = rules["body.cl"]
    assert "word-break: keep-all" in body
    assert "overflow-wrap: break-word" in body


def test_colours_come_from_tokens() -> None:
    """clinician.css 의 색은 토큰으로.

    6장 예시에 그대로 적힌 #ffffff 와 칩 건수 #a0a0ab 만 예외.
    """
    text = _strip_css_comments(CSS.read_text(encoding="utf-8"))
    assert set(re.findall(r"#[0-9a-fA-F]{3,8}\b", text)) <= {"#ffffff", "#a0a0ab"}


# ---------------------------------------------------------------- 금지 규칙


def test_rule1_status_badge_meta_notice_never_react() -> None:
    rules = _css_rules(CSS.read_text(encoding="utf-8"))
    for selector, body in rules:
        for part in ("status-badge", "meta-text", "notice", "row-end", "number-badge"):
            if part in selector:
                assert "cursor: pointer" not in body, selector
                assert ":hover" not in selector and ":active" not in selector, selector
    ui = _strip_js_comments(UI_JS.read_text(encoding="utf-8"))
    for name in ("statusBadge", "metaText", "notice"):
        body = _function_body(ui, name)
        allowed = re.search(r"allow\('\w+', props, \[([^\]]*)\]\)", body)
        assert allowed, name
        for banned in ("onClick", "href", "tabIndex", "tabindex", "role", "title"):
            assert f"'{banned}'" not in allowed.group(1), (name, banned)
        assert "addEventListener" not in body, name
        assert "tabindex" not in body, name


def test_rule1_and_4_badges_only_through_status_badge() -> None:
    for path, text in _js_sources().items():
        if path == UI_JS:
            continue
        assert "status-badge" not in text, path
    assert "status-badge" not in TEMPLATE.read_text(encoding="utf-8")


def test_rule4_six_tones_only() -> None:
    ui = UI_JS.read_text(encoding="utf-8")
    tones = re.search(r"TONES = Object\.freeze\(\[([^\]]*)\]\)", ui)
    assert tones
    assert re.findall(r"'([\w-]+)'", tones.group(1)) == [
        "neutral",
        "success",
        "warning",
        "info",
        "error",
        "brand-soft",
    ]
    css_tones = {
        m
        for m in re.findall(
            r"\.status-badge--([\w-]+)", CSS.read_text(encoding="utf-8")
        )
    }
    assert css_tones == {"neutral", "success", "warning", "info", "error", "brand-soft"}


def test_rule2_and_16_action_labels() -> None:
    """버튼 · 링크 이름: 숫자만 있지 않고 '중' · '완료'로 끝나지 않음"""
    catalog = _catalog()
    labels = {
        k: v
        for k, v in catalog.items()
        if k.startswith(("clinician.action.", "clinician.header."))
    }
    labels.update(
        {
            k: v
            for k, v in catalog.items()
            if k
            in {
                "clinician.error.copy_ref",
                "clinician.preview.retry",
                "clinician.preview.save",
                "clinician.preview.cancel",
                "clinician.preview.confirm",
                "clinician.preview.delete_request",
                "clinician.preview.expand",
                "clinician.preview.collapse",
                "clinician.preview.open_dialog",
            }
        }
    )
    assert labels
    for key, text in labels.items():
        assert not text.endswith(("중", "완료")), key
        assert not re.fullmatch(r"[\d,.\s%건쪽]+", text), key
    ui = UI_JS.read_text(encoding="utf-8")
    assert "\\uC911" in ui and "\\uC644\\uB8CC" in ui  # 실행 중 검사(checkActionLabel)


def test_rule3_no_action_inside_a_sentence() -> None:
    template = TEMPLATE.read_text(encoding="utf-8")
    for paragraph in re.findall(r"<p\b[^>]*>(.*?)</p>", template, flags=re.S):
        assert "<a" not in paragraph and "<button" not in paragraph
    for path, text in _js_sources().items():
        assert not re.search(
            r"h\('p'[^;]*?(button\(|textLink\(|sourceLink\(|h\('a')", text
        ), path


def test_rule5_text_link_has_no_padding_background_or_border() -> None:
    rules = dict(_css_rules(CSS.read_text(encoding="utf-8")))
    body = rules[".text-link"]
    assert "padding: 0;" in body
    assert "border: 0" in body
    assert "background: none" in body


def test_rule6_and_19_action_bar_guards() -> None:
    ui = _strip_js_comments(UI_JS.read_text(encoding="utf-8"))
    body = _function_body(ui, "actionBar")
    assert "primary on the left" in body
    assert "one primary" in body
    assert "primary at the right end" in body
    assert "Button only" in body


def test_rule8_library_originals_are_not_used() -> None:
    rules = _css_rules(CSS.read_text(encoding="utf-8"))
    for selector, body in rules:
        if selector.startswith(".status-badge"):
            assert "radius-full" not in body and "border: 1px" not in body, selector
        if selector.startswith(".source-link") and "--error" not in selector:
            assert "text-neutral" not in body, selector
    css = CSS.read_text(encoding="utf-8")
    assert "radius: 16px" not in css


QUESTION_BOX_FOCUS = {
    ".cl-chat__input:focus-visible": (
        ".cl-chat__composer:has(.cl-chat__input:focus-visible)"
    ),
    ".cl-ask__input:focus-visible": ".cl-ask:has(.cl-ask__input:focus-visible)",
}


def test_rule9_focus_is_a_ring() -> None:
    rules = _css_rules(CSS.read_text(encoding="utf-8"))
    for selector, body in rules:
        if "outline" in body:
            assert "outline: none" in body, selector
            # 05.01 ⑥ · 04.01 ⑧ 질문 입력: 글자 칸이 아니라 상자에 00.10 포커스 링
            if selector in QUESTION_BOX_FOCUS:
                box = next(b for s, b in rules if s == QUESTION_BOX_FOCUS[selector])
                assert "box-shadow: var(--focus-ring)" in box
                continue
            assert "box-shadow" in body and "focus-ring" in body, selector
        if ":focus" in selector:
            assert ":focus-visible" in selector, selector
    assert any(":where(button, a):focus-visible" in s for s, _ in rules)


def test_rule10_filter_chip_never_navigates() -> None:
    ui = _strip_js_comments(UI_JS.read_text(encoding="utf-8"))
    body = _function_body(ui, "filterChipGroup")
    assert "location.pathname !== path" in body
    assert "fetch(" not in body and "location.assign" not in body and "href" not in body


def test_rule11_aria_pressed_only_on_filter_chips() -> None:
    for path, text in _js_sources().items():
        for match in re.finditer(r"aria-pressed", text):
            before = text[: match.start()]
            owner = before[before.rfind("function ") :].split("(")[0]
            assert owner in {"function filterChipGroup", "function filterChip"}, (
                path,
                owner,
            )
    for selector, _ in _css_rules(CSS.read_text(encoding="utf-8")):
        if "aria-pressed" in selector:
            assert selector.startswith(".filter-chip"), selector
    assert "aria-pressed" not in TEMPLATE.read_text(encoding="utf-8")


def test_rule12_no_tooltip_on_badges_and_numbers() -> None:
    ui = _strip_js_comments(UI_JS.read_text(encoding="utf-8"))
    for name in ("statusBadge", "metaText", "rowEnd"):
        assert "title" not in _function_body(ui, name).replace("'title'", ""), name
    for selector, _ in _css_rules(CSS.read_text(encoding="utf-8")):
        if ".status-badge" in selector or ".number-badge" in selector:
            assert ":hover" not in selector, selector


def test_rule13_icon_button_needs_a_name() -> None:
    ui = _strip_js_comments(UI_JS.read_text(encoding="utf-8"))
    body = _function_body(ui, "iconButton")
    assert "if (!label" in body
    assert "'aria-label': label" in body and "title: label" in body
    template = TEMPLATE.read_text(encoding="utf-8")
    for tag in re.findall(r"<button\b[^>]*>(.*?)</button>", template, flags=re.S):
        visible = re.sub(r"<svg.*?</svg>", "", tag, flags=re.S)
        assert re.sub(r"<[^>]+>", "", visible).strip(), tag


def test_rule14_brand_text_only_on_links() -> None:
    """브랜드색 글자는 TextLink · SourceLink 만.

    배지 '브랜드 연함'의 글자(#3723a9)는 6장 톤 값이라 예외.
    """
    # 사이드바 지금 화면 띠와 목차 지금 절은 브랜드색 글자(12-18 PO, 04.01 ② · ④)
    allowed = (
        ".text-link",
        ".source-link",
        ".status-badge--brand-soft",
        ".cl-sidebar__",
        ".cl-toc__",
    )
    for selector, body in _css_rules(CSS.read_text(encoding="utf-8")):
        for decl in body.split(";"):
            prop, _, value = decl.partition(":")
            if prop.strip() == "color" and ("text-link" in value or "brand" in value):
                assert selector.startswith(allowed), selector


def test_rule16_busy_keeps_the_name() -> None:
    ui = _strip_js_comments(UI_JS.read_text(encoding="utf-8"))
    body = _function_body(ui, "setBusy")
    assert "aria-busy" in body
    assert "textContent" not in body


def test_ghost_button_only_for_toolbar_and_row_menu() -> None:
    for path, text in _js_sources().items():
        if path == UI_JS:
            continue
        assert "variant: 'ghost'" not in text, path
        assert "button--ghost" not in text, path


def test_template_strings_go_through_the_catalog() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    without_comments = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    assert not re.search(r"[가-힣]", without_comments)


@pytest.mark.parametrize("path", sorted(JS_DIR.rglob("*.js")), ids=lambda p: p.name)
def test_modules_use_es_imports_only(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "require(" not in text
    assert "innerHTML = ICONS" in text or "innerHTML" not in text
