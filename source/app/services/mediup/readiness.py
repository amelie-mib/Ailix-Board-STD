"""사전 준비율의 공용 계산(운영콘솔 01.03 ③ · 01.01 ②, 의료진 03.01, AI 엔진사 3차 회신
H-10)

사전 준비율 = 진료 예정 건 중 마감 전에 요약이 준비된 건의 비율이다. 요약할 내용을
읽지 못한 접수 건(의료진 04.03 화면 F)은 분모에는 두고 준비된 건(분자)에서만 뺀다.
분모에서 빼면 스캔 상태가 나쁜 병원일수록 준비율이 높아 보이기 때문이다(01.03 설계
근거). 건수는 따로 보여 병원이 스캔 상태를 고칠 단서로 쓴다.

판정은 여기 하나이고 운영콘솔과 의료진 화면이 같은 함수를 부른다.

- 문서 하나(`content_empty`): 읽기가 완료이고, 읽을 때 남긴 빈 결과 사유
  (`engine_errors.empty_reason` → 읽기 행 `engine_detail.empty.reason`)가
  CONTENT_EMPTY 다. 값에서 다시 판정하지 않는다. 사유를 남기기 전에 끝난 읽기는
  해당하지 않는다.
- 접수 건 하나(`unreadable`): 처리 중인 문서가 없고, 요약에 포함된 문서가 1건 이상이며
  그 모두가 CONTENT_EMPTY 다. 제외된 문서(요약 대상 아님 등)는 보지 않는다.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import Case, CaseDocument, DocumentReading, ReadingStatus
from app.services import engine_errors
from app.services.mediup import forms, status

# 아직 읽는 중인 문서 상태(status.Member.state)
WAITING = ("received", "processing")


def reason_of(reading: DocumentReading | None) -> str | None:
    """읽기에 남은 빈 결과 사유. 완료가 아니거나 사유가 없으면 None"""
    if reading is None or reading.status != ReadingStatus.DONE:
        return None
    empty = (reading.engine_detail or {}).get("empty") or {}
    reason = empty.get("reason")
    return reason if isinstance(reason, str) else None


def content_empty(member: status.Member) -> bool:
    """문서 하나가 '요약할 내용을 읽지 못함'(CONTENT_EMPTY)인지"""
    return reason_of(member.reading) == engine_errors.CONTENT_EMPTY


def unreadable(snap: status.Snapshot) -> bool:
    """접수 건이 '요약할 내용을 읽지 못함'(의료진 04.03 화면 F)인지"""
    if any(m.state in WAITING for m in snap.members):
        return False
    included = snap.included
    return bool(included) and all(content_empty(m) for m in included)


async def unreadable_cases(db: AsyncSession, case_ids: Iterable[int]) -> set[int]:
    """요약할 내용을 읽지 못한 접수 건 id. CONTENT_EMPTY 문서가 있는 건만 골라
    접수 건 판정(`unreadable`)을 한다"""
    ids = sorted(set(case_ids))
    if not ids:
        return set()
    slots = (
        await db.execute(
            select(CaseDocument.case_id, CaseDocument.document_id).where(
                CaseDocument.case_id.in_(ids),
                CaseDocument.received_at.is_not(None),
                CaseDocument.document_id.is_not(None),
            )
        )
    ).tuples()
    docs: dict[int, list[int]] = defaultdict(list)
    for case_id, document_id in slots:
        if document_id is not None:
            docs[case_id].append(document_id)
    if not docs:
        return set()
    wanted = {d for found in docs.values() for d in found}
    latest = (
        select(func.max(DocumentReading.id))
        .where(
            DocumentReading.document_id.in_(wanted),
            DocumentReading.schema_name == forms.NAME,
        )
        .group_by(DocumentReading.document_id)
    )
    marked = {
        reading.document_id
        for reading in await db.scalars(
            select(DocumentReading).where(DocumentReading.id.in_(latest))
        )
        if reason_of(reading) == engine_errors.CONTENT_EMPTY
    }
    candidates = [c for c, found in docs.items() if marked.intersection(found)]
    if not candidates:
        return set()
    found_cases = set()
    for case in await db.scalars(select(Case).where(Case.id.in_(candidates))):
        if unreadable(await status.snapshot(db, case)):
            found_cases.add(case.id)
    return found_cases


@dataclass(frozen=True)
class Prepared:
    """사전 준비율 한 칸. scheduled 는 분모, ready 는 준비된 건(읽지 못한 건 뺌)"""

    scheduled: int
    ready: int
    unreadable: int

    def rate(self) -> int | None:
        if not self.scheduled:
            return None
        return round(self.ready * 100 / self.scheduled)


def prepared(
    scheduled: Iterable[int], ready: Iterable[int], unreadable: set[int]
) -> Prepared:
    """진료 예정 건, 마감 전에 준비된 건, 읽지 못한 건으로 한 칸을 만든다"""
    planned = set(scheduled)
    done = set(ready) & planned
    lost = unreadable & planned
    return Prepared(len(planned), len(done - lost), len(lost))
