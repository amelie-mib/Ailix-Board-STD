"""문서 유형 9개(12-15 PO B안). 유형 값과 순서를 읽는 곳은 여기 한 곳이다(공용)

- 값은 추출 스키마 external_record.json 의 document_type 과 같다.
- 순서는 의료진 04.07 ⑨-1 유형별 묶음 순서다.
- 화면 이름은 i18n `mediup.doctype.{값}`, 유형 안내(04.07 화면 F)의 '이 유형에
  들어가는 문서'는 `mediup.doctype_members.{값}` 에 있다.
- 화면 JS 는 app/static/js/doc-types.js 가 같은 목록을 쓴다.
  tests/clinician/test_doc_types.py 가 둘을 맞춘다.
- 목록 밖 값은 받은 그대로 저장하고, 화면 이름과 집계는 clinical_other 로 본다
  [PO 기본값].
- other(요약 제외 문서)만 요약과 질문 범위에서 빠진다. 판정은 status.py 가 한다.
"""

from __future__ import annotations

from app import i18n

OTHER = "other"  # 요약 제외 문서
CLINICAL_OTHER = "clinical_other"  # 그 밖의 진료기록

TYPES: tuple[str, ...] = (
    "referral_letter",
    "medical_opinion",
    "outpatient_note",
    "discharge_summary",
    "operative_note",
    "lab_result",
    "imaging_report",
    CLINICAL_OTHER,
    OTHER,
)


def canonical(value: str | None) -> str:
    """화면 이름 · 집계용 유형. 목록 밖 값과 값 없음은 그 밖의 진료기록"""
    return value if value in TYPES else CLINICAL_OTHER


def label_key(value: str | None) -> str:
    """화면 이름 i18n 키"""
    return f"mediup.doctype.{canonical(value)}"


def summarized(value: str | None) -> bool:
    """요약 대상 유형인가(other 만 아님)"""
    return canonical(value) != OTHER


def document_names(
    documents: list[tuple[str, str | None, int]], locale: str = i18n.DEFAULT
) -> dict[str, str]:
    """출처에 쓰는 문서 이름 '{종류} {번호}'(12-22 PO). documentId → 이름

    `documents` 는 (documentId, 유형, 번호). 번호는 `status.Member.number` 이고 화면
    case-frame.js 의 docLabels 도 같은 번호를 쓴다. 한 건뿐이어도 번호를 붙이고
    작성일은 붙이지 않는다. 유형 값이 없으면 '문서 {번호}'.
    """
    return {
        document_id: i18n.text(
            "clinician.source.name_numbered",
            locale,
            name=i18n.text(label_key(kind), locale),
            n=number,
        )
        if kind
        else i18n.text("clinician.summary.doc_fallback", locale, n=number)
        for document_id, kind, number in documents
    }
