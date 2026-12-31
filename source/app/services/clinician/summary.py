"""의료진 04.01 ~ 04.03 · 04.11 화면 값(묶음 4). API 경로는 docs/clinician/api-map.md

요약 · 처리 상태 판단은 v2.0 서비스(status.snapshot, routers.cases 의 판 보기)를
그대로 쓰고, 이 모듈은 v2.1.0 화면이 읽는 모양으로 묶기만 한다. 환자 확인 전에는
환자 이름 · 생년월일 · 원문 · 요약을 싣지 않는다(04.02 확인 전 형태, G-05).
"""

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import ProcessingJob
from app.models.local_account import LocalAccount
from app.models.mediup import Case, RevisionStatus, SummaryRevision
from app.services import engine_errors
from app.services.clinician import auth
from app.services.console import jobs as console_jobs
from app.services.mediup import documents, fields, identity, readiness, status

# 04.02 ⑥ 진행 단계(Q-C24 확정). 네 번째 '환자 확인'은 서버 처리 단계가 아니라
# 확인 기록 유무
STEPS = ("received", "finding", "summary", "confirm")
# 04.03 사유 코드(조건별 노출 문구 갈래)
NO_RESULT_REASONS = {
    "system": "ENGINE_UNAVAILABLE",
    "license": "LICENSE_ERROR",
    "check": "CHECK_NEEDED",
    "too_long": "CONTENT_TOO_LONG",
    "no_target": "EMPTY_NO_TARGET",
    # 요약할 내용을 읽지 못함(04.03 화면 F, 12-15 PO). 환자 정보를 뺀 값이 모두 빈 값
    "empty_content": "EMPTY_CONTENT",
    # 모든 문서가 문서 처리 단계에서 실패(화면은 04.11)
    "file": "CORRUPT",
    "upload": "UPLOAD_INCOMPLETE",
}
# 빈 값 판정에서 빼는 환자 정보 항목(04.03 API: 이름, 생년월일). 판정은 운영콘솔 공용
# 요약 단계 분량 초과(04.03 화면 C). 요약 판 실패 코드가 이것일 때만
SUMMARY_TOO_LONG = "CONTENT_TOO_LONG"
TIP_CLOSED = "EVT-CLN-04.01-TIP_CLOSED"
OPERATOR_NOTICE_CLOSED = "EVT-CLN-04.01-OPERATOR_NOTICE_CLOSED"

# 처리 실패 분류는 운영콘솔 대응표(console.jobs.category · ORDER)를 그대로 쓴다.
# 의료진 화면은 분류마다 세 갈래로 동작한다(Figma 04.03 · 04.11, 12-14 보완 지시 1).
#   system: [다시 처리] 누름. 시스템 문제와 응답 없음
#   file: [다시 처리] 없음, 새 접수번호로 재접수. 파일 문제 · 분량 초과 · 전송 미완료
#   held: [다시 처리] 비활성. 라이선스 · 연동 오류 · 확인 필요(UNKNOWN)
RETRY = frozenset({console_jobs.SYSTEM, console_jobs.NO_RESPONSE})
NEW_INTAKE = frozenset({console_jobs.FILE, console_jobs.TOO_LONG, console_jobs.UPLOAD})
CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")

# 04.07 ③ 칩(API-CLN-03 scope)
SCOPE_INCLUDED, SCOPE_EXCLUDED = "included", "excluded"
SCOPE_UNCLASSIFIED = "unclassified"
# 의료진이 '다른 환자 문서'로 뺀 결정의 사유(12-16 PO A-2)
OTHER_PATIENT_REASONS = frozenset({"PATIENT_MISMATCH", "WRONG_PATIENT"})


def _at(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def iso(value: datetime | None) -> str | None:
    found = _at(value)
    return found.isoformat() if found else None


def elapsed_seconds(case: Case, now: datetime | None = None) -> int:
    """'걸린 시간': 접수한 때부터. 진행률과 예상 시간은 만들지 않는다(DEV-07)"""
    start = _at(case.created_at)
    if start is None:
        return 0
    return max(0, int(((now or datetime.now(UTC)) - start).total_seconds()))


def summary_state(snapshot: status.Snapshot) -> str:
    """ready · reading(만드는 중) · no_result · failed · off"""
    if snapshot.latest_done is not None:
        return "ready"
    return {
        "reading": "reading",
        "no_result": "no_result",
        "failed": "failed",
        "summary_off": "off",
    }.get(snapshot.status, "reading")


def steps(snapshot: status.Snapshot) -> list[dict[str, str]]:
    found = snapshot.identity in ("confirmable", "confirmed")
    made = summary_state(snapshot) != "reading"
    return [
        {"code": "received", "state": "done"},
        {"code": "finding", "state": "done" if found else "active"},
        {
            "code": "summary",
            "state": "done" if made else ("active" if found else "waiting"),
        },
        {
            "code": "confirm",
            "state": "done" if snapshot.identity == "confirmed" else "todo",
        },
    ]


def file_stage(member: status.Member) -> str:
    """03.02a 와 같은 파일별 찾기 단계: finding · found · not_found · failed"""
    if member.state == "failed":
        return "failed"
    if member.reading is None or member.state in ("received", "processing"):
        return "finding"
    return "found" if member.identity is not None else "not_found"


def counts(snapshot: status.Snapshot) -> dict[str, int]:
    """04.02a ① · 04.11 ① 집계. 실패는 완료로 세지 않고, 확인 불가는 따로 센다"""
    members = snapshot.members
    unverified = sum(1 for m in members if _unverified(m))
    return {
        "received": len(members),
        "done": sum(1 for m in members if m.state in ("included", "excluded"))
        - unverified,
        "processing": sum(1 for m in members if m.state in ("received", "processing")),
        "failed": sum(1 for m in members if m.state == "failed"),
        "unverified": unverified,
        # 12-16 PO 7: 사이드바 '원문 n건'은 04.07 '전체'와 같은 수(다른 환자 문서 제외)
        "listed": sum(1 for m in members if not other_patient(m)),
    }


def _unverified(member: status.Member) -> bool:
    """확인 불가: 읽기는 끝났지만 이름이나 생년월일을 찾지 못한 문서(D-C1-03)"""
    # 이름 · 생년월일까지 모든 값이 빈 문서(ALL_EMPTY)도 확인 불가다(추가 지시 4.1).
    # 환자 확인 뒤에는 판정이 UNVERIFIABLE 로 남아 identity 가 None 이 아니다. 빼는
    # 사유(status.py UNVERIFIABLE)로 본다(12-16, 전에는 '요약 제외'로 보였다)
    return (
        member.state == "excluded"
        and member.extract_status in ("ok", "empty")
        and member.reason_code == status.UNVERIFIABLE
    )


def finished_documents(snapshot: status.Snapshot) -> list[dict[str, Any]]:
    """04.02 ⑩ 처리가 끝나 원문을 열 수 있는 문서(확인 뒤에만 부른다)"""
    return [
        {
            "documentId": m.slot.public_id,
            "documentType": m.document_type,
            # 문서 이름의 번호(12-22 PO). 화면은 '{종류} {번호}'로 쓴다
            "typeNo": m.number,
            "pages": m.slot.page_count or 0,
            "recordDate": m.segments[0].record_date if m.segments else None,
        }
        for m in snapshot.members
        if m.openable
    ]


def job_view(snapshot: status.Snapshot) -> dict[str, Any]:
    """API-CLN-JOB(04.02). 확인 전에는 파일명과 처리 단계만"""
    case = snapshot.case
    confirmed = snapshot.identity == "confirmed"
    tally = counts(snapshot)
    view: dict[str, Any] = {
        "caseRef": case.public_id,
        "displayNo": case.display_no,
        "identity": snapshot.identity,
        "confirmed": confirmed,
        "summary": summary_state(snapshot),
        "steps": steps(snapshot),
        "elapsedSec": elapsed_seconds(case),
        "counts": tally,
        "canConfirm": snapshot.identity == "confirmable",
    }
    if confirmed:
        view["documents"] = finished_documents(snapshot)
        view["patient"] = patient(case)
    else:
        view["files"] = [
            {
                "position": m.slot.position,
                "fileName": m.slot.source_filename,
                "stage": file_stage(m),
            }
            for m in snapshot.members
        ]
    return view


def patient(case: Case) -> dict[str, Any]:
    """04.01 ⑰ 환자 고정 줄. 등록번호는 환자 확인을 마친 값만"""
    birth = case.patient_birth_date
    body: dict[str, Any] = {
        "name": case.patient_name,
        "birthDate": birth.isoformat() if birth else None,
        "sex": None if case.patient_sex in (None, "unknown") else case.patient_sex,
        "age": identity.age(birth),
    }
    if case.patient_mrn:
        body["mrn"] = case.patient_mrn
    return body


def pages_of(revision: SummaryRevision) -> int:
    """⑭ 범위 줄 '문서 n건(n쪽) 요약'의 쪽 수: 요약에 들어간 문서의 쪽 합"""
    return sum(
        int(m.get("pages") or 0) for m in revision.manifest or [] if m.get("included")
    )


def stale_files(
    snapshot: status.Snapshot, revision: SummaryRevision
) -> list[str | None]:
    """04.01b 배너: 판을 만든 뒤 처리가 끝난 문서. 실패 문서는 조건이 아니다"""
    used = {m.get("documentId") for m in revision.manifest or [] if m.get("included")}
    return [
        m.slot.source_filename
        for m in snapshot.members
        if m.included and m.slot.public_id not in used
    ]


def failure_category(member: status.Member) -> str | None:
    """실패한 문서의 운영콘솔 분류(SYSTEM · FILE · TOO_LONG · LICENSE …)"""
    if member.state != "failed":
        return None
    reading = member.reading
    return console_jobs.category(reading.error_code if reading else None)


def failure_kind(category: str | None) -> str | None:
    if category is None:
        return None
    if category in RETRY:
        return "system"
    return "file" if category in NEW_INTAKE else "held"


def primary_category(snapshot: status.Snapshot) -> str | None:
    """접수 건의 대표 분류. 운영콘솔 failure_of 와 같은 순서(막는 분류가 먼저)"""
    found = {failure_category(m) for m in snapshot.members if m.state == "failed"}
    # 전송 미완료(UPLOAD)는 운영콘솔 ORDER 밖(접수 건 상태로 판단)이라 맨 뒤에 둔다
    order = (*console_jobs.ORDER, console_jobs.UPLOAD)
    return next((c for c in order if c in found), None)


def error_code(snapshot: status.Snapshot) -> str:
    """오류 기록 API 에 보낼 코드. 대문자 제품 공통 코드, 맞지 않으면 분류 이름"""
    latest = snapshot.latest
    codes = [
        (m.reading.error_code or "").upper()
        for m in snapshot.members
        if m.state == "failed" and m.reading is not None
    ]
    if latest is not None and latest.status == RevisionStatus.FAILED:
        codes.insert(0, (latest.error_code or "").upper())
    primary = primary_category(snapshot)
    for code in codes:
        if CODE.fullmatch(code) and (
            primary is None or console_jobs.category(code) == primary
        ):
            return code
    return primary or console_jobs.CHECK


def no_result(snapshot: status.Snapshot) -> dict[str, Any]:
    """04.03 사유 상자. 문의번호는 화면이 오류 기록 API 로 받는다(Q-C49)"""
    failed = [m for m in snapshot.members if m.state == "failed"]
    primary = primary_category(snapshot)
    latest = snapshot.latest
    if summary_too_long(snapshot):
        # 요약 단계 분량 초과(04.03 화면 C): 새 접수번호로 재접수, 재처리 없음
        reason = "too_long"
        primary = console_jobs.TOO_LONG
    elif latest is not None and latest.status == RevisionStatus.FAILED:
        # 요약 만들기 실패는 접수 건 전체를 다시 처리한다(07.01)
        reason = "system"
        primary = console_jobs.SYSTEM
    elif empty_content(snapshot):
        reason = "empty_content"
    elif primary == console_jobs.LICENSE:
        reason = "license"
    elif primary == console_jobs.INTEGRATION:
        reason = "check"
    elif primary in RETRY:
        reason = "system"
    elif primary == console_jobs.CHECK:
        reason = "check"
    elif failed and len(failed) == len(snapshot.members):
        # 모든 문서가 파일 문제 · 문서 처리 단계 분량 초과 · 전송 미완료로 실패. 사유는
        # 04.11 이 보이고(화면이 04.11 로 보낸다) 코드는 대응표 범주 그대로. 옛 '모든 쪽
        # 인식 실패'(FAILED_QUALITY) 갈래는 없앴다(엔진 표에 없음)
        reason = {console_jobs.TOO_LONG: "too_long", console_jobs.UPLOAD: "upload"}.get(
            primary or "", "file"
        )
    else:
        reason = "no_target"
    return {
        "reasonCode": NO_RESULT_REASONS[reason],
        "category": primary,
        "errorCode": error_code(snapshot)
        if reason in ("system", "license", "check")
        else None,
        "openable": sum(1 for m in snapshot.members if m.openable),
        "documents": len(snapshot.members),
    }


async def job_ref(db: AsyncSession, case: Case) -> str | None:
    """오류 기록의 '관련 작업 번호'. 운영콘솔 처리 작업 번호(JOB-nnn) 중 가장 최근"""
    seq = await db.scalar(
        select(ProcessingJob.seq)
        .where(ProcessingJob.case_id == case.id)
        .order_by(ProcessingJob.seq.desc())
        .limit(1)
    )
    return console_jobs.label(seq) if seq is not None else None


async def operator_result(
    db: AsyncSession, row: LocalAccount, case: Case, snapshot: status.Snapshot
) -> int | None:
    """04.01 운영자 재처리 결과 안내(F-03). 운영자가 다시 처리해 만든 판이 지금
    최신 판이고 이 계정이 닫지 않았으면 그 판 번호. 의료진 자신의 재처리는 해당 없음"""
    revision = await db.scalar(
        select(ProcessingJob.new_revision)
        .where(
            ProcessingJob.case_id == case.id,
            ProcessingJob.kind == console_jobs.REPROCESS_JOB,
            ProcessingJob.new_revision.is_not(None),
            ProcessingJob.requester.is_distinct_from(console_jobs.CLINICIAN),
        )
        .order_by(ProcessingJob.seq.desc())
        .limit(1)
    )
    done = snapshot.latest_done
    if revision is None or done is None or done.revision_no != revision:
        return None
    closed = await db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.entity == auth.ENTITY,
            AuditEvent.entity_id == row.subject,
            AuditEvent.detail["event"].as_string() == OPERATOR_NOTICE_CLOSED,
            AuditEvent.detail["case"].as_string() == case.public_id,
            AuditEvent.detail["resultVersion"].as_integer() == revision,
        )
        .limit(1)
    )
    return None if closed is not None else int(revision)


async def failed_again(db: AsyncSession, case: Case) -> bool:
    """04.03 화면 E: 다시 처리한 뒤 같은 사유로 또 실패하면 [다시 처리] 비활성"""
    rows = list(
        await db.scalars(
            select(SummaryRevision)
            .where(SummaryRevision.case_id == case.id)
            .order_by(SummaryRevision.revision_no.desc())
            .limit(2)
        )
    )
    return (
        len(rows) == 2
        and all(r.status == RevisionStatus.FAILED for r in rows)
        and rows[0].error_code == rows[1].error_code
    )


def processing_rows(snapshot: status.Snapshot) -> list[dict[str, Any]]:
    """API-CLN-05 문서 처리 내역(04.02a ④ · 04.11 ②)

    status: done(포함) · other(요약 제외 문서, 원문만) · processing · failed ·
    unverified · extract_empty(추출 항목 없음, 실패로 세지 않음). '항목 추출 실패'
    상태는 두지 않는다(12-16 PO, Figma 04.02a ⑥-1): 엔진 작업이 실패하면 문서 처리
    실패다.
    used 는 지금 요약에 들어갔는지.
    확인 전에는 파일명과 처리 단계만 싣는다(04.02 확인 전 형태).
    """
    confirmed = snapshot.identity == "confirmed"
    revision = snapshot.latest_done
    used = {
        m.get("documentId")
        for m in (revision.manifest if revision else None) or []
        if m.get("included")
    }
    rows = []
    for m in snapshot.members:
        if m.state == "failed":
            state = "failed"
        elif m.state in ("received", "processing"):
            state = "processing"
        elif _unverified(m):
            state = "unverified"
        elif extract_state(m) == "empty":
            state = "extract_empty"
        elif m.state == "excluded":
            state = "other"
        else:
            state = "done"
        row: dict[str, Any] = {
            "docRef": m.slot.public_id,
            "position": m.slot.position,
            "fileName": m.slot.source_filename,
            "status": state,
            "used": m.slot.public_id in used,
            "failure": failure_kind(failure_category(m)),
            "category": failure_category(m),
            "reasonCode": _file_reason(m),
            # 파트로 나눈 문서에서 실패한 파트의 원본 쪽 범위(운영콘솔 공용 판정이 남김)
            "failedPages": failed_pages(m),
            # 04.02a ⑥-1 추출 항목 없음
            "extract": "empty" if state == "extract_empty" else None,
            "openable": confirmed and m.openable,
        }
        rows.append(row)
    return rows


async def tip_closed(db: AsyncSession, row: LocalAccount) -> bool:
    """⑯ 첫 출처 안내: 계정마다 처음 한 번. 닫은 기록은 감사 기록에 한 줄로 남는다"""
    found = await db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.entity == auth.ENTITY,
            AuditEvent.entity_id == row.subject,
            AuditEvent.detail["event"].as_string() == TIP_CLOSED,
        )
        .limit(1)
    )
    return found is not None


def document_rows(snapshot: status.Snapshot) -> list[dict[str, Any]]:
    """API-CLN-03 문서 목록(04.07). 처리 내역 행에 유형 · 작성일 · 쪽 수 · 추출 상태

    status: done · other(요약 제외) · processing · failed · unverified.
    extract: 항목 추출 상태(ok · empty). '추출 항목 없음'은 원문을 그대로 연다.
    scope: ③ 필터 칩(12-16 PO). included(요약 포함) · excluded(요약 제외 문서) ·
    unclassified(미분류). 넷째 칩까지 겹치지 않고 합이 전체다(document_scope).
    다른 환자 문서로 판정된 문서는 이 환자의 원문이 아니라 행과 건수에서 뺀다.
    type 은 받은 값 그대로이고, 처리 중 · 처리 실패면 null 이다. 이름과 묶음은 화면이
    doc-types.js 로 정한다.
    파일명은 환자 확인 뒤에만 싣는다(확인 전에는 이 화면을 열지 않음).
    """
    members = {m.slot.public_id: m for m in snapshot.members}
    rows = []
    for row in processing_rows(snapshot):
        member = members[row["docRef"]]
        if other_patient(member):
            continue
        first = member.segments[0] if member.segments else None
        status_ = "done" if row["status"] == "extract_empty" else row["status"]
        known = status_ not in ("processing", "failed")
        rows.append(
            {
                "docRef": row["docRef"],
                "fileName": row["fileName"],
                "type": member.document_type if known else None,
                "typeNo": member.number if known else None,
                "recordDate": first.record_date if first else None,
                "pages": member.slot.page_count or 0,
                "status": status_,
                "extract": extract_state(member),
                "openable": row["openable"] and status_ in ("done", "other"),
                "scope": document_scope(member, status_),
            }
        )
    return rows


def other_patient(member: status.Member) -> bool:
    """다른 환자 문서로 판정된 문서(12-16 PO A-2)

    - 환자 불일치: 읽은 이름 · 생년월일이 이 환자와 다름(status.py PATIENT_MISMATCH)
    - 의료진이 다른 환자 문서로 뺀 문서: 빼기 결정의 사유가 PATIENT_MISMATCH ·
      WRONG_PATIENT(deletion_requests 의 '다른 환자' 사유와 같은 이름)
    """
    if member.reason_code == status.PATIENT_MISMATCH:
        return True
    decision = member.decision
    return (
        member.state == "excluded"
        and decision is not None
        and not decision.include
        and decision.reason_code in OTHER_PATIENT_REASONS
    )


def document_scope(member: status.Member, state: str) -> str:
    """04.07 ③ 칩 구분(12-16 PO). 네 칩은 겹치지 않고 합이 전체다

    - 요약 포함: 처리 완료이고 요약에 들어간 문서(status.py state included)
    - 요약 제외: 처리 완료이고 요약 제외 문서 유형(status.py OTHER_DOCUMENT_TYPE)
    - 미분류: 처리 중 · 처리 실패 · 확인 불가와, 유형은 요약 대상인데 요약에서 빠진
      이 환자의 문서(의료진이 다른 사유로 뺀 문서 등). 처리 실패한 진료 기록은
      요약 제외가 아니라 미분류다
    """
    if state in ("done", "other"):
        if (
            member.state == "excluded"
            and member.reason_code == status.OTHER_DOCUMENT_TYPE
        ):
            return SCOPE_EXCLUDED
        if member.state == "included":
            return SCOPE_INCLUDED
    return SCOPE_UNCLASSIFIED


def scope_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """③ 칩 건수. 접수 건 전체 기준(검색어 · 기간과 관계없음), all = 나머지 셋의 합"""
    counts = {
        key: sum(1 for r in rows if r["scope"] == key)
        for key in (SCOPE_INCLUDED, SCOPE_EXCLUDED, SCOPE_UNCLASSIFIED)
    }
    return {"all": sum(counts.values()), **counts}


def extract_state(member: status.Member) -> str | None:
    """04.08 ⑧ 항목 추출 상태(C-13, K-43): ok · empty(추출 항목 없음)

    '항목 추출 실패'는 두지 않는다(12-16 PO, Figma 04.02a ⑥-1 · 04.08 ⑧-2). AI 엔진사
    엔진은 읽기와 항목 추출을 한 작업으로 끝내 작업이 실패하면 문서 처리 실패
    (completed 인데 결과가 없으면 MISSING_RESULT)다. 그 전 경로가 남긴 읽기의
    `failed` 는 결과 객체가 없는 읽기라 '추출 항목 없음'으로 보인다.
    empty 는 엔진이 값을 하나도 주지 않은 문서와, 문서 머리(record_headers)만 읽고
    요약 항목 값이 모두 빈 문서(CONTENT_EMPTY, 추가 지시 4.1)다. 빈 값 사유는 워커가
    공용 `engine_errors.empty_reason` 으로 읽기에 남긴 것을 `readiness` 로 읽는다.
    """
    value = member.extract_status
    if value not in (None, "ok"):
        return "empty"
    if member.reading is None:
        return None
    reason = readiness.reason_of(member.reading)
    return (
        "empty"
        if reason in (engine_errors.ALL_EMPTY, engine_errors.CONTENT_EMPTY)
        else "ok"
    )


def content_empty(member: status.Member) -> bool:
    """CONTENT_EMPTY 문서(추가 지시 4.1). 공용 판정(`readiness`)이 읽기에 남긴 사유"""
    return readiness.content_empty(member)


def empty_content(snapshot: status.Snapshot) -> bool:
    """EMPTY_CONTENT 접수 건(4.3, 04.03 화면 F). 사전 준비율과 같은 공용 판정"""
    return readiness.unreadable(snapshot)


def partial_documents(snapshot: status.Snapshot) -> list[dict[str, Any]]:
    """07.01 부분 완료 문서(추가 지시 3절): 처리 실패와 환자 정보 확인 불가로 빠진 문서

    파일명은 싣지 않는다. 화면은 몇 번째 문서인지와 사유(failed · unverified)만 쓴다.
    """
    found = []
    for m in snapshot.members:
        if m.state == "failed":
            reason = "failed"
        elif m.state == "excluded" and m.reason_code == status.UNVERIFIABLE:
            reason = "unverified"
        else:
            continue
        found.append(
            {"docRef": m.slot.public_id, "position": m.slot.position, "reason": reason}
        )
    return found


def summary_too_long(snapshot: status.Snapshot) -> bool:
    """요약 단계 분량 초과(04.03 화면 C, 03.01 '문서 분량이 많아 요약하지 못함')"""
    latest = snapshot.latest
    return (
        latest is not None
        and latest.status == RevisionStatus.FAILED
        and latest.error_code == SUMMARY_TOO_LONG
    )


def _file_reason(member: status.Member) -> str | None:
    """04.11 실패 사유 표기. 옛 FAILED_QUALITY 는 엔진이 더 주지 않아 싣지 않는다"""
    code = documents.failure_code(member)
    return None if code == "FAILED_QUALITY" else code


def failed_pages(member: status.Member) -> list[dict[str, int]]:
    """실패한 파트의 쪽 범위 [{from, to}]. 읽기 행 engine_detail 의 맞는 모양만"""
    reading = member.reading
    if member.state != "failed" or reading is None:
        return []
    found = (reading.engine_detail or {}).get("failedPages")
    if not isinstance(found, list):
        return []
    return [
        {"from": item["from"], "to": item["to"]}
        for item in found
        if isinstance(item, dict)
        and isinstance(item.get("from"), int)
        and isinstance(item.get("to"), int)
    ]


def _filled(value: Any) -> bool:
    return value is not None and bool(str(value).strip())


def document_groups(
    member: status.Member, groups: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """04.08 · 04.10 추출 결과 행(추가 지시 2, C-1 · C-5)

    값 유무는 값 칸(값 칸이 없는 범주는 항목 이름)의 글이 비었는지로만 정한다. 엔진은
    빈 값에도 쪽과 좌표를 붙여 보내므로 좌표로 정하지 않는다. 빈 행은 empty 를 달고
    위치 강조(box)를 싣지 않는다. 강조는 글이 있는 값 칸의 좌표로만 한다(항목 이름
    좌표로 대신 강조하지 않는다). 강조할 값 좌표가 없으면 쪽 이동만 한다.
    """
    reading = member.reading
    raw = (reading.locations if reading is not None else None) or {}
    shown = []
    for group in groups:
        rows = []
        for row in group["rows"]:
            path = str(row["factId"]).split(":", 1)[-1]
            category = path.split("[", 1)[0]
            columns = fields.COLUMNS.get(category, ("", (), None, None))
            name_key, value_keys = columns[0], columns[1]
            empty = not _filled(row.get("value") if value_keys else row.get("name"))
            box = None
            for key in value_keys or (name_key,):
                leaf = raw.get(f"{path}.{key}")
                if (
                    isinstance(leaf, dict)
                    and _filled(leaf.get("value"))
                    and isinstance(leaf.get("page"), int)
                    and leaf["page"] >= 1
                    and leaf.get("coordinates")
                ):
                    box = {"page": leaf["page"], "regions": [leaf["coordinates"]]}
                    break
            rows.append({**row, "empty": empty, "box": None if empty else box})
        shown.append({**group, "rows": rows})
    return shown
