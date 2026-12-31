"""ADM 04.05 오류 기록 (TEST-ADM-ERR-01 ~ 03)

의료진 화면 쪽 기록(API-CLN-ERR-REPORT)과 운영콘솔 조회를 함께 본다. 합성 계정과 합성
코드만 쓴다. 문장, 파일명, 환자 정보는 받지도 내려 주지도 않는다.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import ErrorRecord, ErrorTally
from app.routers import error_reports
from app.services.console import errors, policy
from tests.console.conftest import API, BROWSER, HOST, ORG, clinical_login, login
from tests.console.test_jobs import (
    FILE_NAME,
    PATIENT_NAME,
    audit,
    listing,
    new_case,
    row_of,
    team,
)

REPORT = HOST + "/api/v1/error-reports"
PUBLIC = HOST + "/api/v1/public/error-reports"
ROW_KEYS = {
    "errorRef",
    "at",
    "firstAt",
    "kind",
    "screenId",
    "code",
    "jobRef",
    "repeatCount",
    "incidentRef",
    "state",
}


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    error_reports.limiter.reset()


def body(screen: str, code: str, **extra: Any) -> dict[str, Any]:
    return {"screenId": screen, "code": code, "requestId": str(uuid4()), **extra}


async def errors_list(client: AsyncClient, **params: str) -> dict[str, Any]:
    response = await client.get(API + "/errors", headers=BROWSER, params=params)
    assert response.status_code == 200, response.text
    assert PATIENT_NAME not in response.text and FILE_NAME not in response.text
    data: dict[str, Any] = response.json()
    return data


async def test_copied_inquiry_number_opens_its_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-ERR-01: 의료진 04.12 의 문의번호로 찾으면 그 줄이 열린다

    같은 원인은 한 줄로 묶인다.
    """
    people = await team(db_session)
    await new_case(db_session, people["kim"], 1)
    assert (await login(client, "ops01")).status_code == 200
    job_ref = row_of(await listing(client), 1)["jobRef"]

    headers = await clinical_login(client, "10231")
    first_body = body("04.12", "SOURCE_LINK_MISSING", jobRef=job_ref)
    first = await client.post(REPORT, json=first_body, headers=headers)
    assert first.status_code == 201, first.text
    first_ref = first.json()["errorRef"]
    assert errors.REF.match(first_ref)
    # 같은 requestId 는 같은 번호(두 번 기록하지 않음)
    again = await client.post(REPORT, json=first_body, headers=headers)
    assert again.json()["errorRef"] == first_ref
    second = await client.post(
        REPORT,
        json=body("04.12", "SOURCE_LINK_MISSING", jobRef=job_ref),
        headers=headers,
    )
    second_ref = second.json()["errorRef"]
    assert second_ref != first_ref
    other = await client.post(
        REPORT, json=body("05.07b", "ENGINE_UNAVAILABLE"), headers=headers
    )
    assert other.status_code == 201
    assert len(list(await db_session.scalars(select(ErrorRecord)))) == 3

    assert (await login(client, "ops01")).status_code == 200
    found = await errors_list(client, ref=second_ref.lower())
    assert found["matchedRef"] == second_ref
    [row] = found["items"]
    assert set(row) == ROW_KEYS
    assert (row["errorRef"], row["kind"], row["screenId"], row["jobRef"]) == (
        first_ref,
        "SOURCE_OPEN_ERROR",
        "04.12",
        job_ref,
    )
    assert (row["repeatCount"], row["state"]) == (2, "REPEATED")

    detail = await client.get(API + f"/errors/{second_ref}", headers=BROWSER)
    assert detail.status_code == 200
    d = detail.json()
    assert (d["errorRef"], d["affectedUsers"], d["preLogin"]) == (first_ref, 1, False)
    assert d["firstAt"] <= d["lastAt"]
    assert {s["service"] for s in d["relatedServices"]} == {"ENGINE", "STORAGE"}
    assert all(s["status"] in ("OK", "ISSUE", "UNKNOWN") for s in d["relatedServices"])

    # 오늘 목록: 같은 원인은 한 줄, 최신 발생 순, 칩 건수
    today = await errors_list(client)
    assert [r["kind"] for r in today["items"]] == [
        "CHAT_SUSPENDED",
        "SOURCE_OPEN_ERROR",
    ]
    assert today["counts"]["ALL"] == 2 and today["counts"]["SOURCE_OPEN_ERROR"] == 1
    chat = await errors_list(client, kind="CHAT_SUSPENDED")
    assert [r["code"] for r in chat["items"]] == ["ENGINE_UNAVAILABLE"]
    assert chat["counts"]["ALL"] == 2

    # 04.01 문의번호 칸에도 처음 번호가 보이고, ERR 번호로 작업을 찾는다
    assert row_of(await listing(client), 1)["errorRef"] == first_ref
    assert [r["jobRef"] for r in (await listing(client, q=second_ref))["items"]] == [
        job_ref
    ]
    views = await audit(db_session, "ERROR_LOG_VIEWED")
    assert len(views) == 4 and views[1]["errorRef"] == first_ref
    # 감사에는 찾은 문의번호를 남기지 않고 찾았는지만 남긴다
    assert views[0]["searched"] is True and second_ref not in str(views[0])
    page = await client.get(f"{HOST}/console/errors?ref={second_ref}", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="errors"' in page.text


async def test_no_sentence_file_name_or_patient(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-ERR-02: 문장, 파일명, 환자 정보는 받지 않고 어디에도 없다"""
    await team(db_session)
    headers = await clinical_login(client, "10231")
    for bad in (
        body("04.12", "source link missing"),
        body("04.12", f"ERR_{PATIENT_NAME}"),
        body("04.12", "SOURCE_LINK_MISSING", message=f"{FILE_NAME} 열기 실패"),
        body("04.12", "SOURCE_LINK_MISSING", fileName=FILE_NAME),
        body("99.99", "SOURCE_LINK_MISSING"),
        body("04.12", "SOURCE_LINK_MISSING", jobRef="문서 3번"),
    ):
        response = await client.post(REPORT, json=bad, headers=headers)
        assert response.status_code == 422, bad
    assert not list(await db_session.scalars(select(ErrorRecord)))
    columns = set(ErrorRecord.__table__.columns.keys())
    assert columns == {
        "id",
        "tenant",
        "error_ref",
        "group_ref",
        "kind",
        "screen_id",
        "code",
        "job_seq",
        "account_hash",
        "incident_ref",
        "at",
        # ⑧-1 원인 값과 원본 남음 여부(Q-302). 서버가 정하는 값이고 글은 받지 않는다
        "copy_missing_reason",
        "original_available",
    }
    ok = await client.post(REPORT, json=body("04.11", "CORRUPT"), headers=headers)
    assert ok.status_code == 201
    assert (await login(client, "ops01")).status_code == 200
    data = await errors_list(client)
    assert set(data["items"][0]) == ROW_KEYS
    detail = await client.get(API + f"/errors/{ok.json()['errorRef']}", headers=BROWSER)
    assert PATIENT_NAME not in detail.text and FILE_NAME not in detail.text
    assert "10231" not in detail.text and "김의료" not in detail.text


async def test_pre_login_auth_server_error(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-ERR-03: 02.02 인증 서버 오류의 문의번호로 그 종류 줄이 열린다"""
    await team(db_session)
    made = await client.post(PUBLIC, json=body("02.02", "AUTH_SERVER_UNAVAILABLE"))
    assert made.status_code == 201, made.text
    ref = made.json()["errorRef"]
    # 로그인 전 기록은 화면 번호와 코드만. 다른 화면, 작업 번호는 받지 않는다
    assert (await client.post(PUBLIC, json=body("04.12", "X_CODE"))).status_code == 422
    with_job = body("02.02", "AUTH_SERVER_UNAVAILABLE", jobRef="JOB-001")
    assert (await client.post(PUBLIC, json=with_job)).status_code == 422
    # kind 는 보낼 수 있고(12-14 Figma), 화면 번호의 종류와 다르면 422
    typed = body("02.02", "AUTH_SERVER_UNAVAILABLE", kind="AUTH_SERVER_ERROR")
    assert (await client.post(PUBLIC, json=typed)).status_code == 201
    wrong = body("02.02", "AUTH_SERVER_UNAVAILABLE", kind="UPLOAD_ERROR")
    res = await client.post(PUBLIC, json=wrong)
    assert res.status_code == 422 and res.json()["error"]["code"] == "KIND_MISMATCH"
    # ④ 칩 순서: '요약 결과 없음'은 '문서 처리 실패' 다음
    assert errors.KINDS[2:4] == ("PROCESS_FAILED", "SUMMARY_MISSING")

    assert (await login(client, "admin01")).status_code == 200
    [row] = (await errors_list(client, ref=ref))["items"]
    assert (row["errorRef"], row["kind"], row["screenId"]) == (
        ref,
        "AUTH_SERVER_ERROR",
        "02.02",
    )
    d = (await client.get(API + f"/errors/{ref}", headers=BROWSER)).json()
    assert (d["affectedUsers"], d["preLogin"]) == (0, True)

    # 요청 빈도 제한
    monkeypatch.setattr(settings, "mediup_error_report_rate_per_minute", 1)
    error_reports.limiter.reset()
    assert (await client.post(PUBLIC, json=body("02.02", "A_CODE"))).status_code == 201
    assert (await client.post(PUBLIC, json=body("02.02", "A_CODE"))).status_code == 429

    # 계정관리자는 이 화면이 없다
    assert (await login(client, "acct01")).status_code == 200
    assert (await client.get(API + "/errors", headers=BROWSER)).status_code == 403
    missing = await client.get(API + "/errors/ERR-00000000", headers=BROWSER)
    assert missing.status_code == 403


async def test_expired_records_leave_only_counts(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """보존: 접속기록과 같은 기간이 지나면 지우고 건수만 남긴다 [제안]"""
    old = ErrorRecord(
        id=str(uuid4()),
        tenant=ORG,
        error_ref="ERR-0000ABCD",
        group_ref="ERR-0000ABCD",
        kind=errors.PROCESS_FAILED,
        screen_id="04.11",
        code="CORRUPT",
        at=datetime.now(UTC) - timedelta(days=3),
    )
    db_session.add(old)
    await db_session.commit()
    # 기간을 정하지 않았으면 지우지 않는다
    assert await errors.expire(db_session, ORG) == 0

    async def one_day(db: Any, tenant: str, name: str) -> dict[str, Any]:
        return {"classes": {"ACCESS_LOG": {"duration": 1, "unit": "DAY"}}}

    monkeypatch.setattr(policy, "applied_value", one_day)
    assert await errors.expire(db_session, ORG) == 1
    assert not list(await db_session.scalars(select(ErrorRecord)))
    [tally] = list(await db_session.scalars(select(ErrorTally)))
    assert (tally.kind, tally.count) == (errors.PROCESS_FAILED, 1)
