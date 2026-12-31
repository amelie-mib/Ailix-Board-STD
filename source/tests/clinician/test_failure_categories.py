"""의료진 04.03 · 04.11 · 03.01 처리 실패 분류, 운영자 재처리, 점검 중

묶음 4 회신 F-01 ~ F-06.

분류는 운영콘솔 대응표(app.services.console.jobs.category)를 그대로 쓴다. 분류마다
합성 응답 하나로 [다시 처리] 상태와 04.03 사유 · 03.01 보조 문구를 본다. 계정, 문서,
엔진 응답은 모두 합성이다.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import IntakeLimit, ProcessingJob
from app.services.clinician import summary
from app.services.console import jobs as console_jobs
from app.services.mediup import status
from tests.clinician.cases_helpers import (
    CASES,
    case_row,
    listed,
    person,
    read,
    record,
    signed_in,
    upload,
)
from tests.clinician.test_summary import events, ready_case
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)
from tests.mediup.test_v121_api import _refused

# 분류 7가지(12-14 보완 지시 1) + UNKNOWN. 코드 → (분류, 04.11 갈래, 04.11 [다시 처리]
# 막은 사유, 04.03 사유 코드)
CATEGORIES = [
    ("ENGINE_UNAVAILABLE", "SYSTEM", "system", None, "ENGINE_UNAVAILABLE"),
    # 응답 없음은 운영콘솔 커밋 H 부터 의료진도 다시 처리한다(H-5, Q-166 해결)
    ("NO_RESPONSE", "NO_RESPONSE", "system", None, "ENGINE_UNAVAILABLE"),
    # 모든 문서가 문서 처리 단계에서 실패하면 화면은 04.11 이고 코드는 대응표 범주
    # 그대로다. 옛 '모든 쪽 인식 실패'(FAILED_QUALITY)는 엔진 표에 없어 없앴다
    ("CORRUPT", "FILE", "file", "NOT_RETRYABLE", "CORRUPT"),
    ("CONTENT_TOO_LONG", "TOO_LONG", "file", "NOT_RETRYABLE", "CONTENT_TOO_LONG"),
    ("UPLOAD_INCOMPLETE", "UPLOAD", "file", "NOT_RETRYABLE", "UPLOAD_INCOMPLETE"),
    ("LICENSE_ERROR", "LICENSE", "held", "LICENSE_ERROR", "LICENSE_ERROR"),
    ("INTEGRATION_ERROR", "INTEGRATION", "held", "INTEGRATION_ERROR", "CHECK_NEEDED"),
    ("UNKNOWN", "UNKNOWN", "held", "CHECK_REQUIRED", "CHECK_NEEDED"),
]


async def fail_with(db: AsyncSession, case_ref: str, code: str | None) -> None:
    """실패한 문서 읽기의 코드를 바꾼다(엔진 대응표 코드를 흉내 낸 합성 응답)"""
    snap = await status.snapshot(db, await case_row(db, case_ref))
    for member in snap.members:
        if member.state == "failed" and member.reading is not None:
            member.reading.error_code = code
    await db.commit()


def job(
    case_id: int, seq: int, kind: str, state: str, **extra: object
) -> ProcessingJob:
    return ProcessingJob(
        id=str(uuid4()),
        tenant=ORG,
        seq=seq,
        case_id=case_id,
        kind=kind,
        intake_case_id=case_id if kind == console_jobs.INTAKE_JOB else None,
        state=state,
        created_at=datetime.now(UTC),
        **extra,
    )


@pytest.mark.parametrize(("code", "category", "kind", "blocked", "reason"), CATEGORIES)
async def test_failure_category_drives_reprocess_button(
    client: AsyncClient,
    db_session: AsyncSession,
    code: str,
    category: str,
    kind: str,
    blocked: str | None,
    reason: str,
) -> None:
    """F-01 · F-06: 분류마다 04.11 행 갈래와 [다시 처리](접수 건 전체) 상태"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    await fail_with(db_session, case, code)
    body = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()
    failed = [d for d in body["docs"] if d["status"] == "failed"]
    assert failed[0]["category"] == category
    assert failed[0]["failure"] == kind
    assert "errorRef" not in failed[0]
    assert body["reprocess"]["enabled"] is True
    assert body["reprocess"]["allowed"] is (blocked is None)
    assert body["reprocess"]["reasonCode"] == blocked
    assert body["reprocess"]["limitReason"] is None


@pytest.mark.parametrize(("code", "category", "kind", "blocked", "reason"), CATEGORIES)
def test_no_result_reason_follows_console_table(
    code: str, category: str, kind: str, blocked: str | None, reason: str
) -> None:
    """F-01: 04.03 사유 코드. 모든 문서가 같은 분류로 실패한 합성 접수 건"""
    member = SimpleNamespace(
        state="failed",
        reading=SimpleNamespace(error_code=code),
        openable=False,
    )
    snap = SimpleNamespace(members=[member, member], latest=None, included=[])
    found = summary.no_result(snap)  # type: ignore[arg-type]
    assert found["reasonCode"] == reason
    assert found["reasonCode"] != "FAILED_QUALITY"
    assert found["category"] == category
    assert "errorRef" not in found
    # 문의번호는 시스템 형태(A)에서만 오류 기록 API 로 받는다
    system_form = reason in ("ENGINE_UNAVAILABLE", "LICENSE_ERROR", "CHECK_NEEDED")
    assert (found["errorCode"] is not None) is system_form


def test_mixed_set_keeps_reprocess_and_new_intake() -> None:
    """F-01 섞인 묶음: 다시 처리할 수 있는 분류가 하나라도 있으면 시스템 형태"""
    system = SimpleNamespace(
        state="failed", reading=SimpleNamespace(error_code="TIMEOUT"), openable=False
    )
    broken = SimpleNamespace(
        state="failed", reading=SimpleNamespace(error_code="CORRUPT"), openable=False
    )
    snap = SimpleNamespace(members=[system, broken], latest=None, included=[])
    found = summary.no_result(snap)  # type: ignore[arg-type]
    assert found["reasonCode"] == "ENGINE_UNAVAILABLE"
    assert found["errorCode"] == "TIMEOUT"
    assert summary.failure_kind(summary.failure_category(broken)) == "file"  # type: ignore[arg-type]


async def test_c04_empty_result_is_check_needed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """C04: 실패인데 코드가 없는 결과는 대응표의 UNKNOWN(확인 필요)"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    await fail_with(db_session, case, None)
    body = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()
    failed = [d for d in body["docs"] if d["status"] == "failed"]
    assert failed[0]["category"] == console_jobs.CHECK
    assert failed[0]["failure"] == "held"
    assert body["reprocess"]["reasonCode"] == "CHECK_REQUIRED"


async def test_c07_one_file_failure_leaves_the_rest(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """C07(3차 회신으로 기대값 고침): 엔진 작업은 문서마다 따로라 파일 하나의 실패는
    그 문서만 실패다. 나머지는 요약에 들어간다(부분 결과가 아니라 다른 작업의 결과)"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    await fail_with(db_session, case, "ENCRYPTED")
    body = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()
    states = sorted(d["status"] for d in body["docs"])
    assert states == ["done", "failed"]
    assert [d["used"] for d in body["docs"] if d["status"] == "done"] == [True]
    summary_body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert summary_body["status"] == "READY"


async def test_c08_partial_result_with_system_failure_can_retry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """C08(3차 회신으로 기대값 고침): 다른 문서의 작업이 끝났고 한 문서의 작업이
    시스템 문제로 failed 면 [다시 처리] 누름. failed 작업 안의 결과는 쓰지 않는다"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    await fail_with(db_session, case, "TIMEOUT")
    body = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()
    assert body["revision"]["included"] == 1
    assert body["reprocess"] == {
        "enabled": True,
        "allowed": True,
        "reasonCode": None,
        "limitReason": None,
    }
    assert body["errorCode"] == "TIMEOUT"


async def test_operator_reprocess_disables_button(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """F-02: 운영자가 다시 처리하는 중이면 [다시 처리] 비활성(REPROCESS_IN_PROGRESS)"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    await fail_with(db_session, case, "TIMEOUT")
    row = await case_row(db_session, case)
    db_session.add(job(row.id, 2, console_jobs.REPROCESS_JOB, console_jobs.READING))
    await db_session.commit()
    body = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()
    assert body["reprocess"]["allowed"] is False
    assert body["reprocess"]["reasonCode"] == "REPROCESS_IN_PROGRESS"


async def test_job_ref_is_latest_console_job(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """F-05: 오류 기록의 관련 작업 번호는 운영콘솔 작업 번호(JOB-nnn), 없으면 비움"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    url = f"{CASES}/{case}/processing?screen=04.11"
    assert (await client.get(url, headers=h)).json()["jobRef"] is None
    row = await case_row(db_session, case)
    db_session.add(job(row.id, 7, console_jobs.INTAKE_JOB, console_jobs.LIVE))
    await db_session.commit()
    assert (await client.get(url, headers=h)).json()["jobRef"] == "JOB-007"


async def test_operator_result_notice_once_per_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """F-03: 운영자 재처리로 만든 판이 최신이면 안내, 닫으면 같은 계정에 다시 안 보임"""
    h, case = await ready_case(client, db_session)
    row = await case_row(db_session, case)
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["operatorResult"] is None
    newest = body["revision"]["revisionNo"]
    db_session.add(
        job(
            row.id,
            3,
            console_jobs.REPROCESS_JOB,
            console_jobs.DONE,
            new_revision=newest,
        )
    )
    await db_session.commit()
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["operatorResult"] == newest
    closed = await client.post(
        f"{CASES}/{case}/operator-result",
        json={"resultVersion": newest},
        headers=h,
    )
    assert closed.status_code == 204
    logged = await events(db_session, summary.OPERATOR_NOTICE_CLOSED)
    assert len(logged) == 1
    assert logged[0]["case"] == case and logged[0]["resultVersion"] == newest
    # 감사 기록에는 접수 건과 판 번호만. 본문 · 환자 정보 없음
    assert set(logged[0]) <= {
        "event",
        "case",
        "resultVersion",
        "tenant",
        "role",
        "mediupAudit",
    }
    again = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert again["operatorResult"] is None


async def test_own_reprocess_shows_no_operator_notice(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """F-03: 운영자 작업이 만든 판이 최신이 아니면(의료진이 다시 만든 판) 안내 없음"""
    h, case = await ready_case(client, db_session)
    row = await case_row(db_session, case)
    db_session.add(
        job(row.id, 3, console_jobs.REPROCESS_JOB, console_jobs.DONE, new_revision=99)
    )
    await db_session.commit()
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["operatorResult"] is None


async def test_clinician_requested_reprocess_shows_no_operator_notice(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """04.01 F-03: 의료진이 [다시 처리]로 만든 판이 최신이면 운영자 안내가 없음"""
    h, case = await ready_case(client, db_session)
    row = await case_row(db_session, case)
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    own = job(
        row.id,
        3,
        console_jobs.REPROCESS_JOB,
        console_jobs.DONE,
        new_revision=body["revision"]["revisionNo"],
    )
    own.requester = console_jobs.CLINICIAN
    db_session.add(own)
    await db_session.commit()
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["operatorResult"] is None


async def test_maintenance_pauses_without_failure(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """F-04: 점검 중이면 04.02 안내 줄이 '잠시 멈춤'. 처리 단계와 상태는 그대로"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    job_url = f"{CASES}/{case}/job"
    before = (await client.get(job_url, headers=h)).json()
    assert before["paused"] is False
    db_session.add(
        IntakeLimit(tenant=ORG, reason="MAINTENANCE", since=datetime.now(UTC))
    )
    await db_session.commit()
    after = (await client.get(job_url, headers=h)).json()
    assert after["paused"] is True
    assert after["steps"] == before["steps"]
    assert after["summary"] == before["summary"]


async def test_reprocess_install_value_defaults_to_on(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Q-C45: 설치 값이 없으면 [다시 처리]가 보인다(기본 켬). 끄면 숨긴다"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    url = f"{CASES}/{case}/processing?screen=04.11"
    assert (await client.get(url, headers=h)).json()["reprocess"]["enabled"] is True
    monkeypatch.setattr(settings, "mediup_console_reprocess_supported", False)
    assert (await client.get(url, headers=h)).json()["reprocess"]["enabled"] is False


async def test_list_shows_too_long_reason_for_all_failed_case(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """F-01 03.01: 분량 초과로만 실패한 건은 보조 '문서 분량이 많아 처리하지 못함'"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read([_refused(), _refused()])
    await fail_with(db_session, case, "CONTENT_TOO_LONG")
    items = (await listed(client, h))["items"]
    mine = next(i for i in items if i["caseRef"] == case)
    assert mine["status"] == "NEEDS_REINTAKE"
    assert {"code": "too_long"} in mine["meta"]


async def test_list_keeps_processing_failed_for_other_categories(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read([_refused(), _refused()])
    items = (await listed(client, h))["items"]
    mine = next(i for i in items if i["caseRef"] == case)
    assert {"code": "processing_failed"} in mine["meta"]
