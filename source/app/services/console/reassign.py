"""담당 의료진 재지정(ADM 02.06)과 담당 변경 요청(의료진 03.01 ⑭)이 함께 쓰는 규칙.

접수 건의 번호, 접수 경로, 진료 예정일, 담당자 이름만 다룬다.
환자 이름, 파일명, 문서 내용은 읽지 않는다.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clinical_credentials import Clinician
from app.models.local_account import LocalAccount
from app.models.mediup import Case
from app.services.mediup import delegated_intake

# 02.06 ④ 접수 경로. 자동 인입과 일괄 올리기는 묶음 3(03.09)이 `cases.channel` 에 적는다
SELF, DELEGATED, AUTO_SCAN, AUTO_EXPORT, BULK = (
    "SELF",
    "DELEGATED",
    "AUTO_SCAN",
    "AUTO_EXPORT",
    "BULK",
)
CHANNELS = {"scan": AUTO_SCAN, "export": AUTO_EXPORT, "bulk": BULK}

# 의료진 03.01 ⑭ 요청 사유
REQUEST_REASONS = ("NOT_MY_PATIENT", "OTHER_DOCTOR", "OTHER")
# 02.06 ⑧ 재지정 대기 사유
HANDOVER_REASONS = ("DEPARTURE_HANDOVER", "LEAVE", "DEPT_MOVE", "OTHER")
# CLOSED: 요청한 의료진의 접근이 중지되어 닫힘(ADM 02.03)
OPEN, DONE, UNSET, REJECTED, CLOSED = "OPEN", "DONE", "UNSET", "REJECTED", "CLOSED"
# 반려 사유를 요청한 의료진에게 보이는 기간(02.06 반려 대화상자 "7일 동안")
REJECT_VISIBLE_DAYS = 7


def subject_of(reference: str | None, tenant: str) -> str | None:
    prefix = f"person:{tenant}:"
    if reference and reference.startswith(prefix):
        return reference.removeprefix(prefix)
    return None


@dataclass(frozen=True)
class Person:
    subject: str
    name: str
    dept: str | None
    role: str

    def view(self) -> dict[str, object]:
        return {"userRef": self.subject, "name": self.name, "dept": self.dept}


async def people(db: AsyncSession, tenant: str) -> dict[str, Person]:
    rows = await db.scalars(select(LocalAccount).where(LocalAccount.tenant == tenant))
    return {r.subject: Person(r.subject, r.display, r.department, r.role) for r in rows}


async def clinicians(db: AsyncSession, tenant: str) -> dict[str, Clinician]:
    """넘겨받을 수 있는 의료진: 같은 병원의 사용 중인 '의료진' 역할 계정"""
    roster = await delegated_intake.active_roster(db, tenant)
    rows = await db.scalars(
        select(LocalAccount.subject).where(
            LocalAccount.tenant == tenant,
            LocalAccount.role == "clinician",
            LocalAccount.state == "active",
        )
    )
    allowed = set(rows)
    return {s: person for s, person in roster.items() if s in allowed}


def channel(case: Case) -> str:
    if case.channel in CHANNELS:
        return CHANNELS[case.channel]
    return DELEGATED if case.receipt_ref else SELF


def uploader_role(case: Case, tenant: str, everyone: dict[str, Person]) -> str | None:
    if channel(case) != BULK:
        return None
    person = everyone.get(subject_of(case.created_by_ref, tenant) or "")
    return person.role if person else None


def unassign_allowed(case: Case, tenant: str, everyone: dict[str, Person]) -> bool:
    """02.06 ⑦-1: 문서 접수 현황(의료진 03.02b)에 보이는 건만 담당 미지정으로 되돌린다.

    '본인'과 의료진 · 진료지원이 올린 '일괄 올리기'는 되돌릴 사람이 없어 막는다.
    """
    kind = channel(case)
    if kind == SELF:
        return False
    if kind == BULK:
        return uploader_role(case, tenant, everyone) == "intake"
    return True


def requested_required(case: Case, tenant: str, everyone: dict[str, Person]) -> bool:
    """의료진 03.01 ⑭: 되돌릴 수 없는 건은 넘겨받을 의료진이 필수"""
    return not unassign_allowed(case, tenant, everyone)


def order_key(case: Case, today: date) -> tuple[int, int, int]:
    """02.06 ④ 오늘 진료를 맨 위에, 그다음 진료 예정일 가까운 순. 날짜 없는 건은 끝"""
    if case.visit_date is None:
        return (2, 0, case.display_no)
    if case.visit_date == today:
        return (0, 0, case.display_no)
    gap = (case.visit_date - today).days
    return (1, gap if gap >= 0 else 10_000 - gap, case.display_no)
