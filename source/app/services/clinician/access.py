"""의료진 서비스 역할과 권한(00.05) — 서버 판정의 단일 원본

역할 4종(개발 판정 단위): 의료진(전문의) SPECIALIST, 의료진(전공의) RESIDENT,
진료지원 SUPPORT, 문서접수 INTAKE. 계정(LocalAccount)의 role · position 에서 나온다.
화면에서 숨기는 것으로 끝내지 않는다 — API 는 여기의 require_* 로 막는다.

- 승인 권한은 직위 기본값(ADM 03.03 ④)과 계정별 예외(ADM 02.02). 판정은 운영콘솔의
  approve_state 를 그대로 쓴다(읽기만, 운영콘솔 코드는 고치지 않음).
- 전공의 · 진료지원은 담당 교수로 지정된 교수의 환자 문서만(종료일이 지난 지정은 빠짐).
- 환자 확인 전 문서 열람은 403 PATIENT_UNCONFIRMED(00.03, 03.03).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.exceptions import AppException
from app.models.local_account import LocalAccount
from app.services.console import accounts as console_accounts
from app.services.console import settings as console_settings

from .settings import ClinicianSettings


class Role(StrEnum):
    SPECIALIST = "SPECIALIST"
    RESIDENT = "RESIDENT"
    SUPPORT = "SUPPORT"
    INTAKE = "INTAKE"


class Can(StrEnum):
    INTAKE = "intake"  # 문서 접수(03.02)
    BATCH_UPLOAD = "batch_upload"  # 일괄 올리기(의료진, 진료지원만)
    INTAKE_STATUS = "intake_status"  # 문서 접수 현황(03.02b)
    ASSIGN = "assign"  # 담당 의료진 지정
    PATIENT_CHECK = "patient_check"  # 환자 확인(03.03)
    READ = "read"  # 요약과 원문(04)
    ASK = "ask"  # 기록에 질문하기(05)
    DRAFT = "draft"  # 검토 초안 작성과 저장(06)
    APPROVE = "approve"  # 승인(06.06)
    OUTPUT = "output"  # 승인본 복사와 출력(08)


BASE: dict[Role, frozenset[Can]] = {
    Role.SPECIALIST: frozenset(
        {
            Can.INTAKE,
            Can.BATCH_UPLOAD,
            Can.INTAKE_STATUS,
            Can.ASSIGN,
            Can.PATIENT_CHECK,
            Can.READ,
            Can.ASK,
            Can.DRAFT,
            Can.OUTPUT,
        }
    ),
    Role.RESIDENT: frozenset(
        {
            Can.INTAKE,
            Can.BATCH_UPLOAD,
            Can.INTAKE_STATUS,
            Can.ASSIGN,
            Can.PATIENT_CHECK,
            Can.READ,
            Can.ASK,
            Can.DRAFT,
            Can.OUTPUT,
        }
    ),
    # 승인본 복사 · 출력은 00.05 '할 수 있는 일'에 없어 막는다(보수적, Q-C08)
    Role.SUPPORT: frozenset(
        {
            Can.INTAKE,
            Can.BATCH_UPLOAD,
            Can.INTAKE_STATUS,
            Can.PATIENT_CHECK,
            Can.READ,
            Can.ASK,
            Can.DRAFT,
        }
    ),
    Role.INTAKE: frozenset({Can.INTAKE, Can.INTAKE_STATUS, Can.ASSIGN}),
}

# 역할별 들어갈 수 있는 화면 영역(00.05 '화면' 칸)
AREAS: dict[Role, frozenset[str]] = {
    Role.SPECIALIST: frozenset({"01", "02", "03", "04", "05", "06", "07", "08"}),
    Role.RESIDENT: frozenset({"01", "02", "03", "04", "05", "06", "07", "08"}),
    Role.SUPPORT: frozenset({"01", "02", "03", "04", "05", "06"}),
    Role.INTAKE: frozenset({"01", "02", "03.02", "03.02a", "03.02b"}),
}


@dataclass(frozen=True)
class Actor:
    subject: str
    role: Role
    can: frozenset[Can]
    approve_exception: bool  # 승인 권한이 직위 기본값과 다른 계정
    supervisors: frozenset[str]  # 담당 교수(지정이 살아 있는 것만)

    def allowed(self, what: Can) -> bool:
        return what in self.can

    def in_area(self, screen: str) -> bool:
        """'04.01' 같은 화면 번호가 이 역할의 영역 안인지"""
        areas = AREAS[self.role]
        return screen in areas or screen[:2] in areas


def role_of(row: LocalAccount) -> Role | None:
    if row.role == "clinician":
        if row.position == "SPECIALIST":
            return Role.SPECIALIST
        if row.position == "RESIDENT":
            return Role.RESIDENT
        return None  # 직위가 없는 의료진 계정은 판정하지 않는다(막음)
    if row.role == "support":
        return Role.SUPPORT
    if row.role == "intake":
        return Role.INTAKE
    return None


def actor_of(
    row: LocalAccount,
    applied: console_settings.Applied,
    hospital: ClinicianSettings,
    supervisors: Iterable[str] = (),
) -> Actor | None:
    role = role_of(row)
    if role is None:
        return None
    can = set(BASE[role])
    approve, exception = console_accounts.approve_state(row, applied)
    if role in (Role.SPECIALIST, Role.RESIDENT) and approve:
        can.add(Can.APPROVE)
    if role is Role.SUPPORT and not hospital.support_patient_check:
        can.discard(Can.PATIENT_CHECK)
    if not hospital.record_chat:
        can.discard(Can.ASK)
    if not hospital.review:
        can -= {Can.DRAFT, Can.APPROVE, Can.OUTPUT}
    return Actor(
        subject=row.subject,
        role=role,
        can=frozenset(can),
        approve_exception=exception,
        supervisors=frozenset(supervisors)
        if role in (Role.RESIDENT, Role.SUPPORT)
        else frozenset(),
    )


# ------------------------------------------------------------------ 서버 판정


def forbidden() -> AppException:
    return AppException("FORBIDDEN", "forbidden", status_code=403)


def require(actor: Actor | None, what: Can) -> Actor:
    if actor is None or not actor.allowed(what):
        raise forbidden()
    return actor


def can_see_case(actor: Actor, owner_subject: str) -> bool:
    """접수 건의 담당 의료진(owner)으로 열람 범위를 판정한다.
    전문의는 자기 담당, 전공의 · 진료지원은 담당 교수의 환자 문서만,
    문서접수는 열람 없음"""
    if actor.role is Role.INTAKE:
        return False
    if actor.role is Role.SPECIALIST:
        return owner_subject == actor.subject
    return owner_subject in actor.supervisors


def case_unavailable() -> AppException:
    """02.05: 권한 없음, 삭제, 없는 접수 건, 다른 기관 접수 건을 같은 404 로 답한다.
    접수 건이 있는지, 누구의 것인지 드러내지 않는다.
    감사(CASE_ACCESS_DENIED)는 부르는 쪽이 남긴다."""
    return AppException(
        "CASE_NOT_AVAILABLE",
        "문서를 열 수 없습니다. 담당 환자 문서에서 다시 확인해 주세요.",
        status_code=404,
    )


def require_case(
    actor: Actor | None, owner_subject: str | None, what: Can = Can.READ
) -> Actor:
    """owner_subject 가 None 이면 없는 접수 건(또는 다른 기관). 권한 없음과 같은 답"""
    actor = require(actor, what)
    if owner_subject is None or not can_see_case(actor, owner_subject):
        raise case_unavailable()
    return actor


def require_patient_confirmed(confirmed: bool) -> None:
    """환자 확인 전에는 요약 · 원문 · 질문 · 검토를 내지 않는다
    (403 PATIENT_UNCONFIRMED)"""
    if not confirmed:
        raise AppException(
            "PATIENT_UNCONFIRMED", "patient unconfirmed", status_code=403
        )


def require_approved_output(approved: bool) -> None:
    """복사 · 출력 · 내보내기는 승인본만(08)"""
    if not approved:
        raise AppException("NOT_APPROVED", "not approved", status_code=409)
