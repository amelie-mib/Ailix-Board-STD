"""ADM 04.05 ⑧-1 질문 사본 없음의 원인과 06.01 정리 계기(Q-302, 12-16 PO)

처리 직후 정리는 접수 건마다 ENGINE_STORE_DELETED(AFTER_PROCESSING) 한 번, 질문 사본
없음(ENGINE_COPY_MISSING) 오류 기록은 그 계기로 원인을 정한다. 합성 접수 건과 합성
엔진 번호만 쓴다. 감사와 응답에 파일 번호, 파일명, 환자 정보가 없다.
"""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.console import DeletionTrack, ErrorRecord
from app.models.documents import Document
from app.models.mediup import Case, EngineCopy, ReadingStatus
from app.routers import error_reports
from app.services import audit_log, engine_cleanup
from app.services.agent_service import CHECKING, DELETED, KEPT
from app.services.console import errors
from tests.console.conftest import API, BROWSER, HOST, clinical_login, login
from tests.console.test_audit import AUDIT, officer
from tests.console.test_jobs import (
    FILE_NAME,
    PATIENT_NAME,
    listing,
    new_case,
    row_of,
    team,
)

REPORT = HOST + "/api/v1/error-reports"
DONE = ReadingStatus.DONE


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    error_reports.limiter.reset()


def copy(document_id: int, state: str, n: int) -> dict[str, Any]:
    """agent_service 가 남기는 정리 기록 한 개(합성 번호)"""
    return {
        "fileId": f"file-{document_id}-{n}",
        "jobIds": [f"job-{document_id}-{n}"],
        "state": state,
        "purgedResponseIds": [f"job-{document_id}-{n}"],
        "triedAt": datetime.now(UTC).isoformat(),
    }


async def originals(db: AsyncSession, *document_ids: int) -> None:
    """원본 파일이 남은 문서(합성)"""
    for document_id in document_ids:
        db.add(
            Document(
                id=document_id,
                public_id="doc_" + uuid4().hex,
                content_hash=uuid4().hex,
                sha1=uuid4().hex,
                size_bytes=10,
                page_count=1,
                content_type="application/pdf",
                storage_key="doc_" + uuid4().hex,
                received_at=datetime.now(UTC),
            )
        )
    await db.commit()


async def store_events(db: AsyncSession) -> list[AuditEvent]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [
        r
        for r in rows
        if r.detail and r.detail.get("event") == engine_cleanup.STORE_DELETED
    ]


async def report_missing(client: AsyncClient, job_ref: str | None) -> str:
    headers = await clinical_login(client, "10231")
    sent = {
        "screenId": "05.07b",
        "code": errors.COPY_MISSING,
        "requestId": str(uuid4()),
        **({"jobRef": job_ref} if job_ref else {}),
    }
    answer = await client.post(REPORT, json=sent, headers=headers)
    assert answer.status_code == 201, answer.text
    ref: str = answer.json()["errorRef"]
    return ref


async def detail_of(client: AsyncClient, ref: str) -> dict[str, Any]:
    assert (await login(client, "ops01")).status_code == 200
    answer = await client.get(API + f"/errors/{ref}", headers=BROWSER)
    assert answer.status_code == 200, answer.text
    assert PATIENT_NAME not in answer.text and FILE_NAME not in answer.text
    data: dict[str, Any] = answer.json()
    return data


async def test_after_processing_cleanup_is_audited_once_per_case(
    db_session: AsyncSession,
) -> None:
    """처리 직후 정리는 접수 건마다 ENGINE_STORE_DELETED(AFTER_PROCESSING) 한 번

    지우는 중(checking)인 사본이 있으면 기다리고, 질문용으로 남긴 사본(kept)은 넣지
    않는다. 감사에는 작업 번호, 남은 수, 정리 계기만 있다.
    """
    people = await team(db_session)
    case = await new_case(db_session, people["kim"], 1, readings=(DONE, DONE))
    rows = engine_cleanup.store(
        db_session, 101, None, [copy(101, DELETED, 1), copy(101, CHECKING, 2)]
    )
    engine_cleanup.store(db_session, 102, None, [copy(102, DELETED, 1)])
    engine_cleanup.store(db_session, 102, None, [copy(102, KEPT, 9)])
    await db_session.commit()

    assert await engine_cleanup.audit_cases(db_session) == 0
    assert await store_events(db_session) == []

    rows[1].state = DELETED
    rows[1].recheck_total = 0
    await db_session.commit()
    assert await engine_cleanup.audit_cases(db_session) == 1
    # 다음 바퀴는 같은 접수 건을 다시 쓰지 않는다
    assert await engine_cleanup.audit_cases(db_session) == 0

    [event] = await store_events(db_session)
    assert (event.entity, event.entity_id) == ("Case", case.public_id)
    assert event.detail is not None
    assert event.detail["cleanupTrigger"] == "AFTER_PROCESSING"
    assert event.detail["purgedResponseIds"] == [
        "job-101-1",
        "job-101-2",
        "job-102-1",
    ]
    assert event.detail["recheckRemaining"] == 0
    text = json.dumps(event.detail, ensure_ascii=False)
    assert "file-" not in text and FILE_NAME not in text and PATIENT_NAME not in text
    kept = await db_session.scalar(select(EngineCopy).where(EngineCopy.state == KEPT))
    assert kept is not None and kept.audited_at is None


async def test_reading_still_running_waits(db_session: AsyncSession) -> None:
    """문서 읽기가 끝나지 않은 접수 건은 다음 바퀴로 미룬다"""
    people = await team(db_session)
    await new_case(db_session, people["kim"], 2, readings=(DONE, ReadingStatus.RUNNING))
    engine_cleanup.store(db_session, 201, None, [copy(201, DELETED, 1)])
    await db_session.commit()
    assert await engine_cleanup.audit_cases(db_session) == 0
    assert await store_events(db_session) == []


async def test_waiting_cases_do_not_hold_back_later_ones(
    db_session: AsyncSession,
) -> None:
    """미룬 접수 건의 사본이 많아도 뒤에 끝난 접수 건은 같은 바퀴에 남는다"""
    people = await team(db_session)
    await new_case(db_session, people["kim"], 7, readings=(DONE, ReadingStatus.RUNNING))
    ready = await new_case(db_session, people["kim"], 8, readings=(DONE,))
    engine_cleanup.store(
        db_session, 701, None, [copy(701, DELETED, n) for n in range(60)]
    )
    engine_cleanup.store(db_session, 801, None, [copy(801, DELETED, 1)])
    await db_session.commit()
    assert await engine_cleanup.audit_cases(db_session) == 1
    [event] = await store_events(db_session)
    assert event.entity_id == ready.public_id


async def test_adm_err_04_copy_missing_after_processing(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEST-ADM-ERR-04: 질문 기능을 끈 채 처리한 합성 건을 질문 기능을 켠 뒤 열어
    05.07b 화면 B 의 문의번호로 찾으면 원인이 '처리 직후 정리됨', 조치가 '07.01 다시
    처리'(원본 남음)
    """
    monkeypatch.setattr(settings, "clinician_chat_enabled", False)
    people = await team(db_session)
    await officer(db_session)
    case = await new_case(db_session, people["kim"], 3, readings=(DONE,))
    await originals(db_session, 301)
    engine_cleanup.store(db_session, 301, None, [copy(301, DELETED, 1)])
    await db_session.commit()
    assert await engine_cleanup.audit_cases(db_session) == 1

    monkeypatch.setattr(settings, "clinician_chat_enabled", True)
    assert (await login(client, "ops01")).status_code == 200
    job_ref = row_of(await listing(client), 3)["jobRef"]
    ref = await report_missing(client, job_ref)

    record = await db_session.scalar(
        select(ErrorRecord).where(ErrorRecord.error_ref == ref)
    )
    assert record is not None
    assert (record.copy_missing_reason, record.original_available) == (
        "PURGED_AFTER_PROCESSING",
        True,
    )
    shown = await detail_of(client, ref)
    assert (shown["code"], shown["kind"], shown["screenId"]) == (
        "ENGINE_COPY_MISSING",
        "CHAT_SUSPENDED",
        "05.07b",
    )
    assert shown["copyMissingReason"] == "PURGED_AFTER_PROCESSING"
    assert shown["originalAvailable"] is True

    # 06.01 상세: 지운 작업 번호, 다시 조회한 남은 수, 정리 계기
    [event] = await store_events(db_session)
    assert event.entity_id == case.public_id
    assert (await login(client, "sec01")).status_code == 200
    item = (
        await client.get(AUDIT + f"/events/AUD-{event.id:08d}", headers=BROWSER)
    ).json()
    assert item["action"] == "ENGINE_STORE_DELETED"
    assert item["intakeNo"] == "003"
    assert item["engineCleanup"] == {
        "trigger": "AFTER_PROCESSING",
        "purgedResponseIds": ["job-301-1"],
        "recheckRemaining": 0,
    }


async def test_original_gone_means_reintake(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """처리 직후 정리됐고 원본이 없으면 originalAvailable 은 false(조치는 재접수)"""
    people = await team(db_session)
    await new_case(db_session, people["kim"], 4, readings=(DONE,))
    engine_cleanup.store(db_session, 401, None, [copy(401, DELETED, 1)])
    await db_session.commit()
    await engine_cleanup.audit_cases(db_session)
    assert (await login(client, "ops01")).status_code == 200
    ref = await report_missing(client, row_of(await listing(client), 4)["jobRef"])
    shown = await detail_of(client, ref)
    assert shown["copyMissingReason"] == "PURGED_AFTER_PROCESSING"
    assert shown["originalAvailable"] is False


async def test_retention_cleanup_wins_and_unknown_is_not_found(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """보존 기간이나 삭제(03.08)로 정리된 건은 PURGED_BY_RETENTION(다시 처리로 되살리지
    않음). 068 전 03.08 감사는 계기 값이 없어도 RETENTION 으로 읽는다. 정리 기록이
    없으면 NOT_FOUND
    """
    people = await team(db_session)
    kept = await new_case(db_session, people["kim"], 5, readings=(DONE,))
    await new_case(db_session, people["kim"], 6, readings=(DONE,))
    await originals(db_session, 501, 601)
    engine_cleanup.store(db_session, 501, None, [copy(501, DELETED, 1)])
    await db_session.commit()
    await engine_cleanup.audit_cases(db_session)
    # 068 전 03.08 감사(계기 값 없음)
    now = datetime.now(UTC)
    db_session.add(
        DeletionTrack(
            id=str(uuid4()),
            tenant="hospital",
            seq=1,
            deletion_id=1,
            case_id=kept.id,
            state="PURGED",
            classes={},
            created_at=now,
            updated_at=now,
        )
    )
    audit_log.record(
        db_session,
        audit_log.UPDATE,
        "DEL-001",
        actor="system",
        entity="DeletionRequest",
        detail={"event": "ENGINE_STORE_DELETED", "result": "DELETED"},
    )
    await db_session.commit()

    assert (await login(client, "ops01")).status_code == 200
    rows = await listing(client)
    gone = await report_missing(client, row_of(rows, 5)["jobRef"])
    unknown = await report_missing(client, row_of(rows, 6)["jobRef"])
    no_job = await report_missing(client, None)

    first = await detail_of(client, gone)
    assert first["copyMissingReason"] == "PURGED_BY_RETENTION"
    second = await detail_of(client, unknown)
    assert (second["copyMissingReason"], second["originalAvailable"]) == (
        "NOT_FOUND",
        True,
    )
    third = await detail_of(client, no_job)
    assert (third["copyMissingReason"], third["originalAvailable"]) == (
        "NOT_FOUND",
        None,
    )


async def test_other_codes_leave_the_new_fields_empty(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """질문 사본 없음이 아닌 오류는 원인 열을 비우고 상세에도 내보내지 않는다"""
    await team(db_session)
    headers = await clinical_login(client, "10231")
    sent = {
        "screenId": "05.07b",
        "code": "ENGINE_UNAVAILABLE",
        "requestId": str(uuid4()),
    }
    answer = await client.post(REPORT, json=sent, headers=headers)
    assert answer.status_code == 201
    ref = answer.json()["errorRef"]
    record = await db_session.scalar(
        select(ErrorRecord).where(ErrorRecord.error_ref == ref)
    )
    assert record is not None
    assert (record.copy_missing_reason, record.original_available) == (None, None)
    shown = await detail_of(client, ref)
    assert "copyMissingReason" not in shown and "originalAvailable" not in shown


async def test_case_without_documents_has_no_cleanup(
    db_session: AsyncSession,
) -> None:
    """접수 건에 걸리지 않은 사본은 감사 없이 넘긴다(다음 바퀴에 다시 보지 않음)"""
    engine_cleanup.store(db_session, 999, None, [copy(999, DELETED, 1)])
    await db_session.commit()
    assert await engine_cleanup.audit_cases(db_session) == 0
    row = await db_session.scalar(select(EngineCopy))
    assert row is not None and row.audited_at is not None
    assert await store_events(db_session) == []
    assert await db_session.scalar(select(Case)) is None
