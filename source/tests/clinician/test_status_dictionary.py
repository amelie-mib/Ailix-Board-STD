"""상태 사전(00.08) — 같은 상태 이름은 어디서나 같은 톤(00.10 금지 17)"""

import json
from collections import defaultdict
from pathlib import Path

import pytest

from app.services.clinician import status

KO = json.loads(
    (Path(__file__).resolve().parents[2] / "app/i18n/ko.json").read_text(
        encoding="utf-8"
    )
)


def test_codes_are_unique() -> None:
    codes = [s.code for s in status.STATUSES]
    assert len(codes) == len(set(codes))


def test_same_label_same_tone() -> None:
    tones: dict[str, set[object]] = defaultdict(set)
    for s in status.STATUSES:
        tones[KO[s.label_key]].add((s.kind, s.tone))
    assert {label: t for label, t in tones.items() if len(t) > 1} == {}


def test_tones_are_the_six() -> None:
    assert {s.tone for s in status.STATUSES} - {None} <= set(status.TONES)


def test_00_08_names_and_codes() -> None:
    """00.08 표의 대표 상태 이름과 개발 값(제안)"""
    expected = {
        "PROCESSING": ("처리 중", "info"),
        "NEEDS_PATIENT_CHECK": ("환자 확인 필요", "warning"),
        "SUMMARY_READY": ("요약 완료", "success"),
        "NEEDS_REINTAKE": ("재접수 필요", "error"),
        "DELETE_REQUESTED": ("삭제 대기", "warning"),
        "NOT_FOUND": ("찾지 못함", "neutral"),
        "SOURCE_CHECK_NEEDED": ("출처 대조 필요", "warning"),
        "DRAFT_OPEN": ("검토 초안 있음", "info"),
        "APPROVED": ("승인본 있음", "brand-soft"),
        "MATCH": ("일치", "success"),
        "MISMATCH": ("불일치", "error"),
        "FILE_REJECTED": ("접수할 수 없음", "error"),
    }
    for code, (label, tone) in expected.items():
        s = status.get(code)
        assert KO[s.label_key] == label, code
        assert s.tone == tone, code


def test_service_and_account_states_are_banners() -> None:
    """00.08 톤 '–' 인 새 접수 제한 · 비밀번호 변경 필요는 배너(12-16 큐 7)"""
    for code, label in (
        ("INTAKE_LIMITED", "새 접수 제한"),
        ("PASSWORD_CHANGE_REQUIRED", "비밀번호 변경 필요"),
    ):
        s = status.get(code)
        assert KO[s.label_key] == label and s.kind == "banner"
        with pytest.raises(status.UndecidedTone):
            status.badge_tone(code)


def test_other_people_results_are_meta_text() -> None:
    """다른 사람이 처리한 결과는 배지가 아니라 보조 문구(00.10 3장)"""
    for code in (
        "DELETE_CANCELLED",
        "ASSIGNEE_CHANGE_REQUESTED",
        "ASSIGNEE_CHANGE_REJECTED",
    ):
        assert status.get(code).kind == "meta"
        with pytest.raises(status.UndecidedTone):
            status.badge_tone(code)


def test_undecided_tone_cannot_be_drawn() -> None:
    with pytest.raises(status.UndecidedTone):
        status.badge_tone("REASSIGN_PENDING")
    assert status.badge_tone("PROCESSING") == "info"


def test_list_statuses_from_the_server_can_be_drawn() -> None:
    """03.01 목록이 받는 대표 상태는 모두 톤이 있다(없으면 화면이 목록을 그리지 못함)"""
    for code in (
        "REINTAKEN",
        "DELETE_REQUESTED",
        "RESTORE_REQUESTED",
        "RESTORE_REJECTED",
    ):
        assert status.badge_tone(code)


def test_badge_label_differs_from_its_action() -> None:
    """금지 7: 배지 문구와 버튼 문구를 같게 쓰지 않음"""
    for s in status.STATUSES:
        for action in s.actions:
            assert KO[action.label_key] != KO[s.label_key], s.code


def test_browser_table_matches() -> None:
    table = status.for_browser()
    assert set(table) == set(status.BY_CODE)
    assert table["APPROVED"]["tone"] == "brand-soft"
    assert table["DELETE_CANCELLED"]["kind"] == "meta"
