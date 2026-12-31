"""역할과 권한(00.05) — 서버 판정. 계정은 모두 합성 값이다"""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import settings
from app.exceptions import AppException
from app.services.clinician import access
from app.services.clinician.access import Can, Role
from app.services.clinician.settings import build
from app.services.console.settings import Applied

APPLIED = Applied(
    clinician_idle_min=30,
    console_idle_min=15,
    dual_role_console=False,
    approve_defaults={"SPECIALIST": True, "RESIDENT": False},
    dept_intake_view=False,
)


def account(
    role: str, position: str | None = None, exception: dict[str, Any] | None = None
) -> Any:
    return SimpleNamespace(
        subject=f"sub-{role}-{position}",
        role=role,
        position=position,
        approve_exception=exception,
    )


# 운영콘솔 키(Applied 필드)로 바꿔 넣는다
FIELDS = {
    "supportPatientCheck": ("role_check", {True: "ALLOW", False: "DENY"}),
    "reviewEnabled": ("review_approval", None),
    "recordChatEnabled": ("qa_enabled", None),
}


def hospital(**values: object) -> Any:
    changes: dict[str, object] = {}
    for key, value in values.items():
        field, table = FIELDS[key]
        changes[field] = table[value] if table and isinstance(value, bool) else value
    return build(replace(APPLIED, **changes))


@pytest.fixture(autouse=True)
def chat_installed() -> None:
    settings.clinician_chat_enabled = True


def test_roles_from_account() -> None:
    assert access.role_of(account("clinician", "SPECIALIST")) is Role.SPECIALIST
    assert access.role_of(account("clinician", "RESIDENT")) is Role.RESIDENT
    assert access.role_of(account("support")) is Role.SUPPORT
    assert access.role_of(account("intake")) is Role.INTAKE
    assert access.role_of(account("clinician", None)) is None
    assert access.role_of(account("operator")) is None


def test_approve_follows_position_default_and_exception() -> None:
    specialist = access.actor_of(
        account("clinician", "SPECIALIST"), APPLIED, hospital()
    )
    resident = access.actor_of(account("clinician", "RESIDENT"), APPLIED, hospital())
    allowed = access.actor_of(
        account("clinician", "RESIDENT", {"value": True, "reason": "x"}),
        APPLIED,
        hospital(),
    )
    assert specialist and specialist.allowed(Can.APPROVE)
    assert resident and not resident.allowed(Can.APPROVE)
    assert allowed and allowed.allowed(Can.APPROVE) and allowed.approve_exception


def test_support_never_approves_and_intake_never_reads() -> None:
    support = access.actor_of(
        account("support", None, {"value": True}), APPLIED, hospital()
    )
    intake = access.actor_of(account("intake"), APPLIED, hospital())
    assert support and not support.allowed(Can.APPROVE)
    assert support.allowed(Can.BATCH_UPLOAD)
    assert (
        intake and not intake.allowed(Can.READ) and not intake.allowed(Can.BATCH_UPLOAD)
    )
    assert intake.allowed(Can.INTAKE) and intake.allowed(Can.ASSIGN)
    with pytest.raises(AppException) as caught:
        access.require(intake, Can.READ)
    assert caught.value.status_code == 403


def test_support_patient_check_follows_hospital_setting() -> None:
    on = access.actor_of(account("support"), APPLIED, hospital())
    off = access.actor_of(
        account("support"), APPLIED, hospital(supportPatientCheck=False)
    )
    assert on and on.allowed(Can.PATIENT_CHECK)
    assert off and not off.allowed(Can.PATIENT_CHECK)


def test_review_off_removes_draft_approve_output() -> None:
    actor = access.actor_of(
        account("clinician", "SPECIALIST"), APPLIED, hospital(reviewEnabled=False)
    )
    assert actor
    assert not ({Can.DRAFT, Can.APPROVE, Can.OUTPUT} & actor.can)
    assert actor.allowed(Can.READ)


def test_chat_off_removes_ask() -> None:
    settings.clinician_chat_enabled = False
    actor = access.actor_of(
        account("clinician", "SPECIALIST"), APPLIED, hospital(recordChatEnabled=True)
    )
    assert actor and not actor.allowed(Can.ASK)


def test_scope_resident_and_support_see_only_supervisor_patients() -> None:
    specialist = access.actor_of(
        account("clinician", "SPECIALIST"), APPLIED, hospital()
    )
    resident = access.actor_of(
        account("clinician", "RESIDENT"), APPLIED, hospital(), supervisors=["prof-1"]
    )
    assert specialist and resident
    assert access.can_see_case(specialist, specialist.subject)
    assert not access.can_see_case(specialist, "someone-else")
    assert access.can_see_case(resident, "prof-1")
    assert not access.can_see_case(resident, "prof-2")
    # 02.05 TEST-A26-0205: 권한 없음과 없는 접수 건은 같은 404, 같은 문구
    with pytest.raises(AppException) as other:
        access.require_case(resident, "prof-2")
    with pytest.raises(AppException) as missing:
        access.require_case(resident, None)
    for caught in (other, missing):
        assert caught.value.status_code == 404
        assert caught.value.code == "CASE_NOT_AVAILABLE"
    assert other.value.message == missing.value.message
    assert "prof-2" not in other.value.message


def test_patient_unconfirmed_is_403() -> None:
    with pytest.raises(AppException) as caught:
        access.require_patient_confirmed(False)
    assert caught.value.status_code == 403
    assert caught.value.code == "PATIENT_UNCONFIRMED"
    access.require_patient_confirmed(True)


def test_output_only_for_approved_version() -> None:
    with pytest.raises(AppException) as caught:
        access.require_approved_output(False)
    assert caught.value.code == "NOT_APPROVED"


def test_areas() -> None:
    intake = access.actor_of(account("intake"), APPLIED, hospital())
    support = access.actor_of(account("support"), APPLIED, hospital())
    assert intake and support
    assert (
        intake.in_area("03.02b")
        and not intake.in_area("03.01")
        and not intake.in_area("04.01")
    )
    assert support.in_area("06.03") and not support.in_area("08.01")
