"""ADM 04.01 문서 처리 작업 (TEST-ADM-JOB-01 ~ 04)

합성 접수 건과 합성 읽기 결과만 쓴다. 환자 이름과 파일명 자리에도 합성 값을 넣고,
화면 API 가 그 값을 내보내지 않는지 본다.
"""

import json
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.case_reprocess import CaseReprocess
from app.models.console import ProcessingJob
from app.models.local_account import LocalAccount
from app.models.mediup import (
    Approval,
    Case,
    CaseDocument,
    CaseState,
    DocumentReading,
    ReadingStatus,
    SummaryRevision,
)
from app.services import clock, worker
from app.services.console import accounts, watcher
from app.services.console import jobs as store
from app.services.mediup import forms
from app.services.summary import generator
from tests.console.conftest import API, BROWSER, ORG, Freeze, login, make, past_day
from tests.console.test_watcher import drop, hospital, pdf, root  # noqa: F401
from tests.mediup import engine_result

ROOT = Path(__file__).resolve().parents[2]
# 합성 환자 정보. 어느 응답에도 나오면 안 된다
PATIENT_NAME = "홍길순"
FILE_NAME = "홍길순_검사결과.pdf"


async def audit(db: AsyncSession, event: str) -> list[dict[str, Any]]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


async def team(db: AsyncSession) -> dict[str, LocalAccount]:
    return {
        "ops": await make(db, "ops01", "이운영", ops=["operator"], dept="의료정보팀"),
        "sys": await make(
            db, "admin01", "박시스", ops=["system_admin"], dept="의료정보팀"
        ),
        "acct": await make(
            db, "acct01", "강계정", ops=["account_manager"], dept="의료정보팀"
        ),
        "kim": await make(
            db, "10231", "김의료", role="clinician", position="SPECIALIST", dept="내과"
        ),
    }


async def new_case(
    db: AsyncSession,
    owner: LocalAccount,
    no: int,
    *,
    readings: tuple[str, ...] = (),
    visit: int | None = None,
    channel: str = "upload",
    created: datetime | None = None,
    codes: tuple[str, ...] = (),
) -> Case:
    """합성 접수 건. readings 가 있으면 문서마다 읽기 결과를 붙여 봉인한다"""
    case = Case(
        public_id="c_" + uuid4().hex,
        display_scope="hospital",
        display_no=no,
        state=CaseState.SEALED if readings else CaseState.OPEN,
        channel=channel,
        clinician_ref=accounts.reference(owner),
        created_by_ref=accounts.reference(owner),
        visit_date=accounts.today() + timedelta(days=visit)
        if visit is not None
        else None,
        patient_name=PATIENT_NAME,
        idempotency_key=str(uuid4()),
    )
    if created is not None:
        case.created_at = created
    db.add(case)
    await db.flush()
    for position, state in enumerate(readings, start=1):
        document_id = no * 100 + position
        db.add(
            CaseDocument(
                public_id="d_" + uuid4().hex,
                case_id=case.id,
                upload_key=str(uuid4()),
                position=position,
                document_id=document_id,
                source_filename=FILE_NAME,
                page_count=1,
                received_at=datetime.now(UTC),
            )
        )
        db.add(
            DocumentReading(
                public_id="r_" + uuid4().hex,
                document_id=document_id,
                schema_name=forms.NAME,
                schema_version="1",
                extraction_hash=uuid4().hex,
                engine="local",
                status=state,
                error_code=(codes[position - 1] if codes else "CORRUPT")
                if state == ReadingStatus.FAILED
                else None,
                # 엔진 오류 원문. 운영콘솔은 내보내지 않는다
                error=f"engine said {PATIENT_NAME}"
                if state == ReadingStatus.FAILED
                else None,
                values={} if state == ReadingStatus.DONE else None,
                locations={} if state == ReadingStatus.DONE else None,
            )
        )
    await db.commit()
    return case


async def listing(client: AsyncClient, **params: str) -> dict[str, Any]:
    response = await client.get(API + "/jobs", headers=BROWSER, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def row_of(body: dict[str, Any], no: int) -> dict[str, Any]:
    return next(r for r in body["items"] if r["intakeNo"] == no)


async def test_partial_failure_is_never_shown_as_success(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-JOB-01: 일부 실패를 전체 성공이나 결과 없음으로 표시하지 않음"""
    people = await team(db_session)
    done = ReadingStatus.DONE
    await new_case(db_session, people["kim"], 1, readings=(done, done))
    await new_case(db_session, people["kim"], 2, readings=(done, ReadingStatus.FAILED))
    await new_case(db_session, people["kim"], 3, readings=(ReadingStatus.FAILED,))
    await new_case(db_session, people["kim"], 4, readings=(ReadingStatus.RUNNING,))
    await new_case(db_session, people["kim"], 5)
    assert (await login(client, "ops01")).status_code == 200

    body = await listing(client)
    assert row_of(body, 1)["status"] == "COMPLETED"
    partial = row_of(body, 2)
    assert partial["status"] == "PARTIAL_SUCCESS"
    assert partial["detail"] == "FAILURE"
    assert row_of(body, 3)["status"] == "FAILED"
    assert row_of(body, 4) | {"jobRef": ""} == row_of(body, 4) | {
        "jobRef": "",
        "stage": "MATCHING",
        "status": "PROCESSING",
        "detail": "QUEUE",
    }
    assert row_of(body, 5)["stage"] == "RECEIVED"
    assert row_of(body, 5)["status"] == "QUEUED"
    # 완료 행은 상세 링크가 없다. '처리 실패' 칩은 일부 실패를 함께 센다
    assert row_of(body, 1)["detail"] is None
    assert body["counts"]["failed"] == 2
    failed = await listing(client, chip="FAILED")
    assert sorted(r["intakeNo"] for r in failed["items"]) == [2, 3]


async def test_stage_names_match_the_clinician_screen() -> None:
    """TEST-ADM-JOB-02: 단계 이름이 의료진 04.02 와 같음"""
    for lang in ("ko", "en"):
        catalog = json.loads((ROOT / f"app/i18n/{lang}.json").read_text("utf-8"))
        assert catalog["console.jobs.stage_received"] == catalog["mediup.step.sent"]
        assert catalog["console.jobs.stage_matching"] == catalog["mediup.step.matching"]
        assert catalog["console.jobs.stage_summary"] == catalog["mediup.step.summary"]
        # 12-14 Figma: 넷째 단계도 의료진 04.02 와 같은 '환자 확인'(Q-124 해결)
        assert catalog["console.jobs.stage_confirm"] == catalog["mediup.step.confirm"]
    assert store.STAGES == ("INTAKE", "RECEIVED", "MATCHING", "SUMMARY", "CONFIRM")


async def test_no_patient_name_folder_or_file_name_anywhere(
    client: AsyncClient,
    db_session: AsyncSession,
    root: Path,  # noqa: F811
) -> None:
    """TEST-ADM-JOB-03: 작업 표와 위반 표에 환자 이름, 환자 폴더 이름, 파일명이 없음"""
    await hospital(db_session, root)
    await make(db_session, "ops01", "이운영", ops=["operator"], dept="의료정보팀")
    kim = await db_session.scalar(
        select(LocalAccount).where(LocalAccount.login == "10231")
    )
    assert kim is not None
    await new_case(db_session, kim, 7, readings=(ReadingStatus.FAILED,))
    scan = root / "scan"
    for rel in (
        "내과/김의료_10231/0012345_20261340/홍길순.pdf",
        "내과/김의료_10231/0012345_20261340/두번째.pdf",
        "내과/김의료_10231/0012345_20261126/메모.txt",
        "내과/모르는의사_99999/0054321_20261126/a.pdf",
        "홍길순_스캔.pdf",
    ):
        drop(scan, rel, pdf(rel))
    stats = await watcher.scan_once(db_session, ORG)
    assert stats.held == 5
    assert (await login(client, "ops01")).status_code == 200

    jobs = await client.get(API + "/jobs", headers=BROWSER)
    viol = await client.get(API + "/jobs/violations", headers=BROWSER)
    assert jobs.status_code == viol.status_code == 200
    for text in (jobs.text, viol.text):
        for secret in (
            PATIENT_NAME,
            FILE_NAME,
            "0012345",
            "0054321",
            "20261340",
            "모르는의사",
            ".pdf",
            ".txt",
        ):
            assert secret not in text
    groups = viol.json()["items"]
    # 04.01 은 건수와 사유만. 폴더 위치(진료과 · 담당의 폴더 포함)는 의료진 03.02b 만
    # 받는다(12-14 PO 지시 4번)
    assert all("folderPathMasked" not in g and "folderPath" not in g for g in groups)
    assert "김의료" not in viol.text and "내과" not in viol.text
    assert all(
        set(g)
        == {
            "sourceRef",
            "sourceName",
            "reason",
            "threshold",
            "openCount",
            "lastSavedAt",
        }
        for g in groups
    )
    by_reason = sorted((g["reason"], g["openCount"]) for g in groups)
    # 받는 곳 · 사유가 같으면 한 줄(OD-02). 미해결 건수는 묶음(환자 폴더 · 사유) 수이고
    # 같은 환자 폴더의 두 파일은 한 묶음
    assert by_reason == [("FOLDER_NAME_INVALID", 3), ("FORMAT_NOT_ALLOWED", 1)]
    assert (
        jobs.json()["counts"]["violations"] == sum(g["openCount"] for g in groups) == 4
    )


async def test_today_chip_counts_like_the_overview_banner(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-JOB-04: '오늘 진료' 칩 건수가 01.01 준비 현황 배너의 접수 건수와 같음

    01.01 은 묶음 7 이다. 배너가 쓸 함수(jobs.today_visit_count)와 칩 건수를 맞춘다.
    """
    people = await team(db_session)
    kim = people["kim"]
    await new_case(db_session, kim, 1, visit=0)
    await new_case(db_session, kim, 2, visit=0, readings=(ReadingStatus.DONE,))
    await new_case(db_session, kim, 3, visit=1)
    # 열흘 전에 접수했지만 오늘 진료인 건. 문서 접수 기간(오늘) 밖이어도 칩에 든다
    old = datetime.now(UTC) - timedelta(days=10)
    await new_case(db_session, kim, 4, visit=0, created=old)
    assert (await login(client, "ops01")).status_code == 200

    body = await listing(client)
    assert body["counts"]["today"] == 3
    assert body["counts"]["today"] == await store.today_visit_count(db_session, ORG)
    # 열흘 전 접수 건(4)은 올리기가 멈춰 처리 실패(끝난 작업)라 기본 기간 밖이면
    # '전체'에 없다
    assert body["counts"]["all"] == 3
    today = await listing(client, chip="TODAY")
    assert sorted(r["intakeNo"] for r in today["items"]) == [1, 2, 4]
    # 진료 예정일이 가까운 순. 예정일이 없으면 뒤
    everything = await listing(
        client, dateFrom=(accounts.today() - timedelta(days=11)).isoformat()
    )
    assert [r["intakeNo"] for r in everything["items"]][-1] == 3


async def test_search_is_exact_and_names_are_not_searchable(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    people = await team(db_session)
    for no in (1, 2, 3):
        await new_case(db_session, people["kim"], no)
    assert (await login(client, "ops01")).status_code == 200
    first = await listing(client)
    job = row_of(first, 2)["jobRef"]
    assert job.startswith("JOB-")
    assert [r["intakeNo"] for r in (await listing(client, q=job))["items"]] == [2]
    assert [
        r["intakeNo"] for r in (await listing(client, q="문서 접수 003"))["items"]
    ] == [3]
    assert [r["intakeNo"] for r in (await listing(client, q="3"))["items"]] == [3]
    assert (await listing(client, q=PATIENT_NAME))["items"] == []
    assert (await listing(client, q="JOB-9"))["items"] == []
    # 감사 기록에는 검색어 원문이 남지 않는다
    views = await audit(db_session, "ADMIN_JOB_LIST_VIEW")
    assert len(views) >= 5
    for detail in views:
        assert job not in json.dumps(detail, ensure_ascii=False)
        assert PATIENT_NAME not in json.dumps(detail, ensure_ascii=False)


async def test_job_numbers_are_stable_and_only_operators_see_the_list(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    people = await team(db_session)
    await new_case(db_session, people["kim"], 1)
    await new_case(db_session, people["kim"], 2)
    assert (await login(client, "ops01")).status_code == 200
    first = {r["intakeNo"]: r["jobRef"] for r in (await listing(client))["items"]}
    await new_case(db_session, people["kim"], 3)
    second = {r["intakeNo"]: r["jobRef"] for r in (await listing(client))["items"]}
    assert second[1] == first[1] and second[2] == first[2]
    assert len(set(second.values())) == 3

    for login_id in ("admin01", "acct01"):
        await client.delete(API + "/session", headers=BROWSER)
        assert (await login(client, login_id)).status_code == 200
        denied = await client.get(API + "/jobs", headers=BROWSER)
        assert denied.status_code == 403
        assert denied.json()["error"]["details"] == {"reason": "ROLE_REQUIRED"}
        page = await client.get("https://test/console/jobs", headers=BROWSER)
        assert page.status_code == 403


async def test_period_is_checked(client: AsyncClient, db_session: AsyncSession) -> None:
    await team(db_session)
    assert (await login(client, "ops01")).status_code == 200
    today = accounts.today()
    backwards = await client.get(
        API + "/jobs",
        headers=BROWSER,
        params={
            "dateFrom": today.isoformat(),
            "dateTo": (today - timedelta(days=1)).isoformat(),
        },
    )
    assert backwards.status_code == 422
    too_long = await client.get(
        API + "/jobs",
        headers=BROWSER,
        params={"dateFrom": (today - timedelta(days=40)).isoformat()},
    )
    assert too_long.status_code == 422
    wide = await client.get(
        API + "/jobs",
        headers=BROWSER,
        params={
            "dateFrom": (today - timedelta(days=40)).isoformat(),
            "dateTo": today.isoformat(),
        },
    )
    assert wide.status_code == 422


async def revision(db: AsyncSession, case: Case, no: int = 1) -> None:
    db.add(
        SummaryRevision(
            public_id="s_" + uuid4().hex,
            case_id=case.id,
            revision_no=no,
            schema_name="s",
            schema_version="1",
            composer="c",
            mapper="m",
            trigger="initial",
            status="done",
        )
    )
    await db.commit()


async def detail(client: AsyncClient, ref: str) -> dict[str, Any]:
    response = await client.get(API + f"/jobs/{ref}", headers=BROWSER)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert PATIENT_NAME not in response.text and FILE_NAME not in response.text
    assert "engine said" not in response.text
    return body


async def test_failure_detail_keeps_the_previous_result(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-JOB-02(04.02): 원문 미노출, 제외 자료와 이전 결과 버전 유지 확인"""
    people = await team(db_session)
    done, bad = ReadingStatus.DONE, ReadingStatus.FAILED
    partial = await new_case(
        db_session,
        people["kim"],
        1,
        readings=(done, done, bad),
        codes=("", "", "CORRUPT"),
    )
    await revision(db_session, partial)
    # R-05: 120쪽 문서의 2번 파트만 실패(51 ~ 100쪽), 같은 접수 건의 다른 문서는 성공 →
    # 그 문서는 실패 문서, 접수 건은 일부 실패. 모양이 틀린 칸은 내보내지 않는다
    corrupt = await db_session.scalar(
        select(DocumentReading).where(DocumentReading.error_code == "CORRUPT")
    )
    assert corrupt is not None
    corrupt.engine_detail = {
        "code": "model_invalid_content",
        "step": "extract",
        "jobIds": ["job-3"],
        "failedPages": [{"from": 51, "to": 100}, {"from": "x", "to": None}],
        "flags": [],
    }
    await db_session.commit()
    second = await new_case(
        db_session,
        people["kim"],
        2,
        readings=(done, bad),
        codes=("", "ENGINE_UNAVAILABLE"),
    )
    await new_case(db_session, people["kim"], 3, readings=(bad,), codes=("ODD_CODE",))
    assert (await login(client, "ops01")).status_code == 200
    refs = {r["intakeNo"]: r["jobRef"] for r in (await listing(client))["items"]}

    one = await detail(client, refs[1])
    assert one["status"] == "PARTIAL_SUCCESS"
    assert one["resultVersion"] == 1
    assert [d["state"] for d in one["docs"]][2] == "FAILED"
    assert one["docs"][2] == {
        "position": 3,
        "format": None,
        "pages": 1,
        "sizeBytes": None,
        "state": "FAILED",
        "errorCode": "CORRUPT",
        "category": "FILE",
        "failedPages": [{"from": 51, "to": 100}],
        "flags": [],
    }
    assert (one["errorCode"], one["errorCategory"], one["retryable"]) == (
        "CORRUPT",
        "FILE",
        False,
    )
    assert (one["scope"], one["mixed"], one["httpStatus"], one["requestId"]) == (
        "CASE",
        False,
        None,
        None,
    )
    # 성공한 문서는 남는다(결과 사용 가능 또는 결과 제외). 실패로 바뀌지 않는다
    assert all(d["state"] != "FAILED" for d in one["docs"][:2])

    # Q-236: 엔진 응답 머리글을 남긴 읽기는 그 값을 보인다(머리글 전의 읽기는 비움)
    failed = await db_session.scalar(
        select(DocumentReading)
        .join(CaseDocument, CaseDocument.document_id == DocumentReading.document_id)
        .where(CaseDocument.case_id == second.id, DocumentReading.status == bad)
    )
    assert failed is not None
    failed.engine_request_id = "req-9"
    failed.engine_processing_ms = 4321
    failed.engine_version = "2.1.0"
    failed.engine_calls = [
        {"step": "upload", "status": 200, "requestId": "req-8"},
        {"step": "create", "status": 503, "requestId": "req-9"},
    ]
    await db_session.commit()
    two = await detail(client, refs[2])
    assert (
        two["requestId"],
        two["processingMs"],
        two["engineVersion"],
        two["httpStatus"],
    ) == ("req-9", 4321, "2.1.0", 503)
    assert (two["errorCategory"], two["retryable"], two["retryPositions"]) == (
        "SYSTEM",
        True,
        [2],
    )
    # 재처리 기본값은 켬(AI 엔진사 1, 2차 회신으로 묶음 재처리 확정)
    assert two["reprocessSupported"] is True

    # 대응표에 없는 코드는 UNKNOWN(확인 필요). 요청 사유를 적으면 재처리할 수 있다
    three = await detail(client, refs[3])
    assert (three["errorCode"], three["errorCategory"], three["retryable"]) == (
        "UNKNOWN",
        "UNKNOWN",
        True,
    )
    views = await audit(db_session, "ADMIN_JOB_DETAIL_VIEW")
    assert [v["jobRef"] for v in views] == [refs[1], refs[2], refs[3]]

    missing = await client.get(API + "/jobs/JOB-999", headers=BROWSER)
    assert missing.status_code == 404
    page = await client.get(f"https://test/console/jobs/{refs[1]}", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="job"' in page.text


async def test_failure_table_mixed_license_and_upload(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """04.02 오류 대응표(12-14): 섞인 묶음, 라이선스 차단, 전송 미완료, 권한 없음

    시계를 00:10 에 고정한다. 전날 23:40 에 올리기가 멈춘 건도 기본 목록(최근 24시간)에
    든다(자정 직후 실패하던 시험, 12-15 고정 시계로 바꿈).
    """
    day = past_day()
    frozen(day, time(0, 10))
    created = datetime.combine(day, time(0, 5), clock.zone()).astimezone(UTC)
    people = await team(db_session)
    done, bad = ReadingStatus.DONE, ReadingStatus.FAILED
    await new_case(
        db_session,
        people["kim"],
        11,
        created=created,
        readings=(done, bad, bad),
        codes=("", "TIMEOUT", "ENCRYPTED"),
    )
    await new_case(
        db_session,
        people["kim"],
        12,
        created=created,
        readings=(bad, bad),
        codes=("LICENSE_ERROR", "ENGINE_UNAVAILABLE"),
    )
    await new_case(
        db_session, people["kim"], 13, created=created, readings=(bad,), codes=("",)
    )
    await new_case(
        db_session,
        people["kim"],
        14,
        created=created,
        readings=(bad,),
        # 코드는 받은 그대로 비교한다. 표기가 다르면 확인 필요(H-3, R-09)
        codes=("content_too_long",),
    )
    # 올리기가 10분 넘게 멈춘 접수 건(의료진 '재접수 필요')
    stalled = datetime.combine(
        day - timedelta(days=1), time(23, 40), clock.zone()
    ).astimezone(UTC)
    await new_case(db_session, people["kim"], 15, created=stalled)
    assert (await login(client, "ops01")).status_code == 200
    page = await listing(client)
    refs = {r["intakeNo"]: r["jobRef"] for r in page["items"]}

    mixed = await detail(client, refs[11])
    assert (mixed["errorCategory"], mixed["retryable"], mixed["mixed"]) == (
        "SYSTEM",
        True,
        True,
    )
    assert mixed["retryPositions"] == [2]
    # 재처리 실행 권한이 없는 운영자: 버튼은 비활성, 사유 '재처리 권한이 있는 운영자만'
    assert mixed["permitted"] is False
    licence = await detail(client, refs[12])
    assert (licence["errorCode"], licence["errorCategory"]) == (
        "LICENSE_ERROR",
        "LICENSE",
    )
    assert licence["retryable"] is False and licence["retryPositions"] == []
    empty = await detail(client, refs[13])
    # 코드 없는 실패는 확인 필요. EMPTY_RESULT 는 이제 실패 코드가 아니라 completed
    # 읽기의 표식이다(H-2)
    assert empty["docs"][0]["errorCode"] == "UNKNOWN"
    assert (empty["errorCategory"], empty["retryable"]) == ("UNKNOWN", True)
    long = await detail(client, refs[14])
    assert (long["errorCode"], long["errorCategory"], long["retryable"]) == (
        "UNKNOWN",
        "UNKNOWN",
        True,
    )
    upload = await detail(client, refs[15])
    assert (upload["errorCode"], upload["errorCategory"], upload["retryable"]) == (
        "UPLOAD_INCOMPLETE",
        "UPLOAD",
        False,
    )
    assert upload["status"] == "FAILED"


# ---------------------------------------------------------------- 04.03


async def approve(db: AsyncSession, case: Case, seq: int = 1) -> None:
    """합성 승인본. 내용은 비워 둔다"""
    db.add(
        Approval(
            public_id="a_" + uuid4().hex,
            case_id=case.id,
            seq=seq,
            review_draft_id=seq,
            review_revision=1,
            base_revision_id=1,
            approved_at=datetime.now(UTC),
            attester_display="김의료",
            attester_ref="local:x",
            attester_assurance="asserted",
            attest_mode="professional",
            schema_name="s",
            schema_version="1",
            renderer="r",
            header={},
            snapshot=[],
            review_ops=[],
            copy_text="",
            copy_sections=[],
            snapshot_hash="h",
            copy_text_hash="h",
        )
    )
    await db.commit()


def ask(key: str = "k-0000000001", **extra: Any) -> dict[str, Any]:
    return {
        "scope": "CASE",
        "reason": "엔진 일시 장애 뒤 다시 처리",
        "checks": ["TARGET", "UNIT", "IMPACT", "DUPLICATE"],
        "requestId": str(uuid4()),
        "idempotencyKey": key,
        **extra,
    }


async def reprocess_setup(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: Any,
    *,
    extra: bool = True,
    supported: bool = True,
) -> tuple[dict[str, LocalAccount], Case, str]:
    monkeypatch.setattr(settings, "mediup_console_reprocess_supported", supported)
    people = await team(db)
    if extra:
        people["ops"].extra_permissions = ["reprocess"]
        await db.commit()
    done, bad = ReadingStatus.DONE, ReadingStatus.FAILED
    case = await new_case(
        db, people["kim"], 1, readings=(done, bad), codes=("", "ENGINE_UNAVAILABLE")
    )
    await revision(db, case)
    await approve(db, case)
    assert (await login(client, "ops01")).status_code == 200
    ref = row_of(await listing(client), 1)["jobRef"]
    return people, case, ref


async def test_reprocess_is_idempotent_and_keeps_the_approved_version(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-JOB-03(04.03): 동일 요청 중복 방지와 기존 승인본 보존"""
    _, case, ref = await reprocess_setup(client, db_session, monkeypatch)
    case_id = case.id
    view = await client.get(API + f"/jobs/{ref}/reprocess", headers=BROWSER)
    assert view.status_code == 200, view.text
    assert view.json() == {
        "jobRef": ref,
        "intakeNo": 1,
        "baseRevision": 1,
        "nextRevision": 2,
        "approvedSeq": 1,
        "positions": [2],
        "supported": True,
        "permitted": True,
        "blocked": None,
    }

    first = await client.post(
        API + f"/jobs/{ref}/reprocess", json=ask(), headers=BROWSER
    )
    assert first.status_code == 202, first.text
    new_ref = first.json()["newJobRef"]
    assert first.json()["status"] == "ACCEPTED" and new_ref != ref
    # 같은 idempotencyKey: 앞서 만든 작업을 돌려준다
    again = await client.post(
        API + f"/jobs/{ref}/reprocess", json=ask(), headers=BROWSER
    )
    assert again.status_code == 200 and again.json()["newJobRef"] == new_ref
    # 다른 키로 같은 접수 건: 앞 작업은 마지막 작업이 아니고, 새 작업은 진행 중
    stale = await client.post(
        API + f"/jobs/{ref}/reprocess", json=ask("k-0000000002"), headers=BROWSER
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "JOB_SUPERSEDED"
    busy = await client.post(
        API + f"/jobs/{new_ref}/reprocess", json=ask("k-0000000003"), headers=BROWSER
    )
    assert busy.status_code == 409
    assert busy.json()["error"]["code"] == "REPROCESS_IN_PROGRESS"
    jobs = list(
        await db_session.scalars(
            select(ProcessingJob).where(ProcessingJob.kind == store.REPROCESS_JOB)
        )
    )
    assert len(jobs) == 1 and jobs[0].positions == [2]
    assert (jobs[0].base_revision, jobs[0].approved_seq) == (1, 1)
    job_id = jobs[0].id

    # 앞 작업은 요청 때의 상태로 남는다
    old = await detail(client, ref)
    assert (old["status"], old["latestJobRef"]) == ("PARTIAL_SUCCESS", new_ref)
    # 목록에는 두 작업이 다 있고, 앞 작업은 요청 때 상태, 새 작업은 재처리 중이다
    states = {r["jobRef"]: r["status"] for r in (await listing(client))["items"]}
    assert states == {ref: "PARTIAL_SUCCESS", new_ref: "RETRYING"}

    # 다시 읽기가 끝나면 새 AI 결과를 만든다. 기존 결과와 승인본은 그대로다
    db_session.expire_all()
    reading = await db_session.scalar(
        select(DocumentReading).where(DocumentReading.document_id == 102)
    )
    assert reading is not None and reading.status == ReadingStatus.QUEUED
    reading.status, reading.values, reading.locations = ReadingStatus.DONE, {}, {}
    await db_session.commit()
    calls: list[tuple[str, str | None]] = []

    async def fake_make(db: Any, made_case: Case, trigger: str, actor: Any) -> Any:
        calls.append((trigger, actor.display))
        return type(
            "Made", (), {"revision": type("R", (), {"revision_no": 2}), "created": True}
        )

    async def composable(db: Any, snap: Any) -> bool:
        return True

    monkeypatch.setattr(store.revisions, "make", fake_make)
    monkeypatch.setattr(store, "_composable", composable)
    assert await store.advance(db_session, ORG) == 1
    db_session.expire_all()
    finished = await db_session.get(ProcessingJob, job_id)
    assert finished is not None
    assert (finished.state, finished.new_revision) == (store.DONE, 2)
    assert calls == [("requested", "이운영")]
    assert await store.approved_seq(db_session, case_id) == 1
    kept = await db_session.scalar(
        select(SummaryRevision).where(SummaryRevision.case_id == case_id)
    )
    assert kept is not None and kept.status == "done"

    requested = await audit(db_session, "REPROCESS_REQUESTED")
    assert len(requested) == 1
    assert requested[0]["jobRef"] == ref and requested[0]["newJobRef"] == new_ref
    assert requested[0]["role"] == "operator" and requested[0]["reason"]
    assert [r["reasonCode"] for r in await audit(db_session, "REPROCESS_REJECTED")] == [
        "JOB_SUPERSEDED",
        "REPROCESS_IN_PROGRESS",
    ]


async def test_reprocess_refusals(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """04.03 비활성 사유: 권한, 엔진 미지원, 의료진 재처리, 파일 문제, 확인 미완료"""
    people, case, ref = await reprocess_setup(
        client, db_session, monkeypatch, extra=False
    )
    # 운영자라도 추가 권한 '재처리 실행'이 없으면 403
    view = await client.get(API + f"/jobs/{ref}/reprocess", headers=BROWSER)
    assert view.status_code == 403
    denied = await client.post(
        API + f"/jobs/{ref}/reprocess", json=ask(), headers=BROWSER
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "PERMISSION_REQUIRED"
    people["ops"].extra_permissions = ["reprocess"]
    await db_session.commit()

    short = await client.post(
        API + f"/jobs/{ref}/reprocess", json=ask(checks=["TARGET"]), headers=BROWSER
    )
    assert short.status_code == 422

    monkeypatch.setattr(settings, "mediup_console_reprocess_supported", False)
    view = await client.get(API + f"/jobs/{ref}/reprocess", headers=BROWSER)
    assert view.json()["blocked"] == "REPROCESS_UNSUPPORTED"
    off = await client.post(API + f"/jobs/{ref}/reprocess", json=ask(), headers=BROWSER)
    assert off.status_code == 409
    assert off.json()["error"]["code"] == "REPROCESS_UNSUPPORTED"
    monkeypatch.setattr(settings, "mediup_console_reprocess_supported", True)

    db_session.add(
        CaseReprocess(
            id=str(uuid4()),
            case_id=case.id,
            owner="o",
            generation=0,
            actor="a",
            actor_display="김의료",
            role="clinician",
            state="queued",
            base_revision=1,
            previous_head=1,
            manifest="m",
            schema_version="1",
            engine_version="e",
            at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    view = await client.get(API + f"/jobs/{ref}/reprocess", headers=BROWSER)
    assert view.json()["blocked"] == "CLINICIAN_REPROCESS_ACTIVE"
    clash = await client.post(
        API + f"/jobs/{ref}/reprocess", json=ask(), headers=BROWSER
    )
    assert clash.status_code == 409
    assert clash.json()["error"]["code"] == "CLINICIAN_REPROCESS_ACTIVE"

    bad = ReadingStatus.FAILED
    kim = people["kim"]
    await db_session.refresh(kim)
    await new_case(db_session, kim, 2, readings=(bad,), codes=("CORRUPT",))
    file_ref = row_of(await listing(client), 2)["jobRef"]
    view = await client.get(API + f"/jobs/{file_ref}/reprocess", headers=BROWSER)
    assert view.json()["blocked"] == "NOT_RETRYABLE"
    refused = await client.post(
        API + f"/jobs/{file_ref}/reprocess", json=ask("k-0000000009"), headers=BROWSER
    )
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "NOT_RETRYABLE"
    assert not list(
        await db_session.scalars(
            select(ProcessingJob).where(ProcessingJob.kind == store.REPROCESS_JOB)
        )
    )
    assert [r["reasonCode"] for r in await audit(db_session, "REPROCESS_REJECTED")] == [
        "PERMISSION_REQUIRED",
        "REPROCESS_UNSUPPORTED",
        "CLINICIAN_REPROCESS_ACTIVE",
        "NOT_RETRYABLE",
    ]
    page = await client.get(
        f"https://test/console/jobs/{ref}/reprocess", headers=BROWSER
    )
    assert page.status_code == 200 and 'data-screen="reprocess"' in page.text


async def mark_empty(db: AsyncSession, case: Case, reasons: list[str | None]) -> None:
    """문서마다 빈 결과 사유(worker._flags 가 남기는 모양)"""
    rows = (
        await db.scalars(
            select(DocumentReading)
            .join(CaseDocument, CaseDocument.document_id == DocumentReading.document_id)
            .where(CaseDocument.case_id == case.id)
            .order_by(CaseDocument.position)
        )
    ).all()
    for reading, reason in zip(rows, reasons, strict=True):
        if reason is None:
            continue
        items = ["diagnoses"] if reason == "REQUIRED_EMPTY" else []
        reading.engine_detail = {
            "jobIds": ["job-1"],
            "flags": ["EMPTY_RESULT"],
            "empty": {"reason": reason, "items": items},
        }
    await db.commit()


def engine_read(kind: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """워커와 같은 함수로 만든 읽기 값 · 위치 · 표식. kind 는 FULL(요약 항목 있음) 또는
    CONTENT_EMPTY(환자 이름 · 생년월일만). 합성 값만"""
    if kind == "FULL":
        result = engine_result.record(name=PATIENT_NAME)
    else:
        header = {
            "document_type": "referral_letter",
            "patient_name": PATIENT_NAME,
            "birth_date": "1960-01-02",
        }
        located = {
            "document_type": engine_result.leaf("referral_letter", 1, 0.05),
            "patient_name": engine_result.leaf(PATIENT_NAME, 1, 0.08),
            "birth_date": engine_result.leaf("1960-01-02", 1, 0.09),
        }
        result = engine_result.completion(
            {"record_headers": [header], "diagnoses": [{"name": ""}]},
            {
                "record_headers": [located],
                "diagnoses": [{"name": engine_result.leaf("", 1, 0.3)}],
            },
        )
    batch = {"file_name": "document_p1.pdf", "status": "COMPLETED", "result": result}
    batches = [batch]
    values, index = generator.extract_data(batches, 50)
    detail = worker._flags(batches, values, forms.current().extraction())
    return values, index.to_dict(), detail


async def read_as(db: AsyncSession, case: Case, kinds: list[str]) -> None:
    """접수 건 문서마다 엔진이 읽은 것처럼 값을 넣는다(포함 문서가 되게)"""
    rows = (
        await db.scalars(
            select(DocumentReading)
            .join(CaseDocument, CaseDocument.document_id == DocumentReading.document_id)
            .where(CaseDocument.case_id == case.id)
            .order_by(CaseDocument.position)
        )
    ).all()
    for reading, kind in zip(rows, kinds, strict=True):
        reading.values, reading.locations, reading.engine_detail = engine_read(kind)
    await db.commit()


async def test_r15_r16_flagged_completed_rows_open_the_detail(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """R-15 · R-16(H-2): 표식이 붙은 완료 행은 상태가 '완료' 그대로이고, 보조 문구
    '읽지 못한 내용 있음'(flagged)과 04.02 링크가 있다. 표식이 없는 완료 행은 링크가
    없다. 04.02 는 표식 행마다 사유와 '의료진 화면'을, 모든 문서가 같은 사유면 접수 건
    줄을 보인다. 항목 이름만 있고 값과 파일명은 없다"""
    people = await team(db_session)
    done = ReadingStatus.DONE
    cases = {
        21: (await new_case(db_session, people["kim"], 21, readings=(done, done))),
        22: (await new_case(db_session, people["kim"], 22, readings=(done,))),
        23: (await new_case(db_session, people["kim"], 23, readings=(done, done))),
        24: (await new_case(db_session, people["kim"], 24, readings=(done,))),
    }
    await mark_empty(db_session, cases[21], ["ALL_EMPTY", "ALL_EMPTY"])
    await mark_empty(db_session, cases[22], ["CONTENT_EMPTY"])
    await mark_empty(db_session, cases[23], ["REQUIRED_EMPTY", None])
    assert (await login(client, "ops01")).status_code == 200
    rows = {r["intakeNo"]: r for r in (await listing(client))["items"]}
    for no in (21, 22, 23):
        assert rows[no]["status"] == "COMPLETED"
        assert (rows[no]["flagged"], rows[no]["detail"]) == (True, "FAILURE")
    assert (rows[24]["flagged"], rows[24]["detail"]) == (False, None)

    def flag(position: int, reason: str, view: str, items: list[str]) -> dict[str, Any]:
        return {
            "position": position,
            "code": "EMPTY_RESULT",
            "reason": reason,
            "items": items,
            "clinicianView": view,
        }

    first = await detail(client, rows[21]["jobRef"])
    assert first["status"] == "COMPLETED"
    assert (first["errorCode"], first["errorCategory"], first["retryable"]) == (
        None,
        None,
        False,
    )
    assert first["flags"] == [
        flag(1, "ALL_EMPTY", "EXCLUDED", []),
        flag(2, "ALL_EMPTY", "EXCLUDED", []),
    ]
    assert first["caseClinicianView"] == "REINTAKE"
    second = await detail(client, rows[22]["jobRef"])
    assert second["flags"] == [flag(1, "CONTENT_EMPTY", "NO_CONTENT", [])]
    assert second["caseClinicianView"] == "NO_CONTENT"
    third = await detail(client, rows[23]["jobRef"])
    assert third["flags"] == [flag(1, "REQUIRED_EMPTY", "UNCHANGED", ["diagnoses"])]
    assert third["caseClinicianView"] is None
    text = json.dumps([first, second, third], ensure_ascii=False)
    assert FILE_NAME not in text and PATIENT_NAME not in text
