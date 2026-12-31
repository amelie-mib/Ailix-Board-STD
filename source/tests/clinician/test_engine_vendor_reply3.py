"""AI 엔진사 3차 회신 의료진 시험

연계 지시 3절 R-01 · R-02 · R-04 · R-05, 추가 지시 6절 V-01 ~ V-08.

판정은 운영콘솔 공용 함수(engine_errors · console.jobs)를 그대로 쓴다. 계정, 문서, 엔진
응답(별첨2 모양: 값마다 _value · page · coordinates)은 모두 합성이다.
"""

from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import DocumentReading, RevisionStatus, SummaryRevision
from app.services import engine_errors
from app.services.agent_service import AgentJobError
from app.services.mediup import revisions, status
from tests.clinician.cases_helpers import (
    CASES,
    V2,
    case_row,
    confirm,
    listed,
    person,
    read,
    record,
    signed_in,
    upload,
)
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    console_env,
)
from tests.mediup.engine_result import box, completion

NAME, BIRTH = "김합성", "1960-01-02"


def blank(value: str, page: int, y: float) -> dict[str, Any]:
    """빈 값에도 쪽과 좌표가 붙어 온다(별첨2 H)"""
    return {"_value": value, "page": page, "coordinates": box(y)}


def emptied(*, patient: bool) -> dict[str, Any]:
    """요약 항목 값이 모두 빈 응답. patient 가 참이면 이름 · 생년월일만 있다"""
    name, birth = (NAME, BIRTH) if patient else ("", "")
    header = {
        "document_type": "",
        "issuer": "",
        "record_date": "",
        "patient_name": name,
        "birth_date": birth,
    }
    values = {
        "record_headers": [header],
        "diagnoses": [{"name": "", "record_date": ""}],
        "medications": [{"name": "", "dose": ""}],
        "results": [{"test_name": "", "value": "", "unit": ""}],
    }
    located = {
        "record_headers": [
            {
                "document_type": blank("", 1, 0.05),
                "record_date": blank("", 1, 0.06),
                "patient_name": blank(name, 1, 0.08),
                "birth_date": blank(birth, 1, 0.09),
            }
        ],
        "diagnoses": [{"name": blank("", 1, 0.3)}],
        "medications": [{"name": blank("", 1, 0.5), "dose": blank("", 1, 0.505)}],
        "results": [{"test_name": blank("", 2, 0.2), "value": blank("", 2, 0.2)}],
    }
    return completion(values, located)


def blank_result_value() -> dict[str, Any]:
    """V-04: 검사 값 하나가 빈 문자열이고 좌표가 붙어 옴. 다른 값은 정상"""
    found = record()
    message = found["choices"][0]["message"]
    import json

    values = json.loads(message["content"])
    values["results"].append({"test_name": "칼륨", "value": "", "unit": ""})
    located = json.loads(message["tool_calls"][0]["function"]["arguments"])
    located["results"].append(
        {"test_name": blank("칼륨", 2, 0.4), "value": blank("", 2, 0.4)}
    )
    return completion(values, located)


async def started(
    client: AsyncClient,
    db: AsyncSession,
    results: list[Any],
    count: int,
    again: list[Any] | None = None,
) -> tuple[dict[str, str], str]:
    """again: 빈 결과를 한 번 다시 낼 때(K-43) 그 응답. 재시도 대기를 건너뛴다"""
    await person(db, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h, count=count)
    await read(results)
    if again:
        await db.execute(update(DocumentReading).values(retry_at=None))
        await db.commit()
        await read(again)
    return h, case


async def mine(client: AsyncClient, h: dict[str, str], case: str) -> dict[str, Any]:
    items = (await listed(client, h))["items"]
    found: dict[str, Any] = next(i for i in items if i["caseRef"] == case)
    return found


async def processing(client: AsyncClient, h: dict[str, str], case: str) -> Any:
    res = await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    assert res.status_code == 200, res.text
    return res.json()


async def set_detail(
    db: AsyncSession, case: str, code: str, detail: dict[str, Any]
) -> None:
    """실패한 읽기에 운영콘솔 공용 판정이 남긴 값(error_code · engine_detail)을 둔다"""
    snap = await status.snapshot(db, await case_row(db, case))
    for member in snap.members:
        if member.state == "failed" and member.reading is not None:
            member.reading.error_code = code
            member.reading.engine_detail = detail
    await db.commit()


# ---------------------------------------------------------------- R(연계 지시 3절)


async def test_r01_a_normal_result_is_summarized(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """R-01: extract 행 content 가 결과. 요약 완료, 처리 실패 0건"""
    h, case = await started(client, db_session, [record(), record()], 2)
    await confirm(client, h, case)
    await revisions.initial_pass(db_session)
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["status"] == "READY"
    assert body["counts"]["failed"] == 0


async def test_r02_an_empty_result_flag_leaves_the_clinician_state_done(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """R-02: EMPTY_RESULT 표식은 운영콘솔에만. 의료진 화면 상태는 '완료' 그대로"""
    h, case = await started(client, db_session, [record(), record()], 2)
    snap = await status.snapshot(db_session, await case_row(db_session, case))
    for member in snap.members:
        assert member.reading is not None
        member.reading.engine_detail = {"flags": [engine_errors.EMPTY_RESULT]}
    await db_session.commit()
    await confirm(client, h, case)
    body = await processing(client, h, case)
    assert [d["status"] for d in body["docs"]] == ["done", "done"]
    assert all("flags" not in d for d in body["docs"])


async def test_r04_a_failed_job_is_a_system_failure(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """R-04: failed 작업(model_server_error)은 결과를 쓰지 않고 시스템 문제.
    의료진 [다시 처리] 누름"""
    failed = AgentJobError("model_invalid_content", "extract", "job-r04")
    h, case = await started(client, db_session, [record(), failed], 2)
    # 시스템 원인은 워커가 다시 내므로 끝난 모양(공용 판정이 남긴 값)을 둔다
    await set_detail(
        db_session,
        case,
        engine_errors.job("model_server_error", "extract").product,
        {"code": "model_server_error", "step": "extract", "jobIds": ["job-r04"]},
    )
    await confirm(client, h, case)
    body = await processing(client, h, case)
    bad = [d for d in body["docs"] if d["status"] == "failed"]
    assert len(bad) == 1
    assert bad[0]["category"] == "SYSTEM" and bad[0]["failure"] == "system"
    assert body["reprocess"]["allowed"] is True


async def test_r05_a_file_problem_fails_only_that_document(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """R-05(12-15 PO 고침): 작업 하나에 파일 하나라 파일 원인은 그 문서 탓이다.
    그 문서만 실패(새 접수번호로 재접수 안내), 나머지 두 건은 요약에 들어간다.
    '확인 필요'로 묶지 않는다"""
    bad = AgentJobError("model_invalid_content", "extract", "job-r05")
    h, case = await started(client, db_session, [record(), record(), bad], 3)
    await confirm(client, h, case)
    await revisions.initial_pass(db_session)
    body = await processing(client, h, case)
    failed = [d for d in body["docs"] if d["status"] == "failed"]
    assert len(failed) == 1
    assert failed[0]["category"] == "FILE" and failed[0]["failure"] == "file"
    assert sorted(d["status"] for d in body["docs"]) == ["done", "done", "failed"]
    assert "causeUnknown" not in failed[0]


# ---------------------------------------------------------------- V(추가 지시 6절)


async def test_v01_every_value_empty_needs_reintake_with_no_failure(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-01: 이름 · 생년월일까지 모든 값이 빈 문서 3건. 03.01 재접수 필요, 03.04 는
    모든 문서가 빈 읽기(새 배너), 처리 실패 0건"""
    empty = emptied(patient=False)
    h, case = await started(client, db_session, [empty] * 3, 3, again=[empty] * 3)
    row = await mine(client, h, case)
    assert row["status"] == "NEEDS_REINTAKE"
    assert {"code": "not_found"} in row["meta"]
    view = (await client.get(f"{V2}/{case}/identity", headers=h)).json()
    assert view["status"] == "blocked"
    assert [d["extractStatus"] for d in view["documents"]] == ["empty"] * 3
    snap = await status.snapshot(db_session, await case_row(db_session, case))
    assert snap.progress["failed"] == 0


async def test_v02_only_patient_values_show_content_empty(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-02: 이름 · 생년월일만 있고 나머지가 빈 문서 3건. 03.01 환자 확인 필요 +
    '요약할 내용을 읽지 못함', 확인 뒤 04.03 화면 F(EMPTY_CONTENT), 처리 실패 0건"""
    h, case = await started(client, db_session, [emptied(patient=True)] * 3, 3)
    await revisions.initial_pass(db_session)
    row = await mine(client, h, case)
    assert row["status"] == "NEEDS_PATIENT_CHECK"
    assert {"code": "content_empty"} in row["meta"]
    assert {"code": "summary_waiting"} not in row["meta"]
    await confirm(client, h, case)
    body = (await client.get(f"{CASES}/{case}/summary?enter=true", headers=h)).json()
    assert body["status"] == "NO_RESULT"
    assert body["noResult"]["reasonCode"] == "EMPTY_CONTENT"
    assert body["noResult"]["errorCode"] is None
    assert body["counts"]["failed"] == 0
    row = await mine(client, h, case)
    assert row["status"] == "SUMMARY_READY"
    assert {"code": "content_empty"} in row["meta"]


async def test_v03_one_content_empty_document_is_left_out_of_the_summary(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-03: 3건 중 1건만 이름 · 생년월일 외 모든 값이 빈 값. 요약은 나머지 2건으로,
    그 문서는 04.02a · 04.08 '추출 항목 없음'"""
    results = [record(), record(), emptied(patient=True)]
    h, case = await started(client, db_session, results, 3)
    await confirm(client, h, case)
    await revisions.initial_pass(db_session)
    body = (await client.get(f"{CASES}/{case}/summary", headers=h)).json()
    assert body["status"] == "READY"
    docs = (await processing(client, h, case))["docs"]
    empty = [d for d in docs if d["status"] == "extract_empty"]
    assert len(empty) == 1 and empty[0]["extract"] == "empty"
    assert sorted(d["status"] for d in docs) == ["done", "done", "extract_empty"]
    view = (
        await client.get(f"{CASES}/{case}/documents/{empty[0]['docRef']}", headers=h)
    ).json()
    assert view["extract"] == "empty"


async def test_v04_an_empty_value_with_coordinates_is_not_found(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-04: 값이 빈 문자열이고 좌표가 있음 → '찾지 못함'(empty), 강조 상자 없음"""
    h, case = await started(client, db_session, [blank_result_value()], 1)
    await confirm(client, h, case)
    docs = (await processing(client, h, case))["docs"]
    view = (
        await client.get(f"{CASES}/{case}/documents/{docs[0]['docRef']}", headers=h)
    ).json()
    rows = [r for g in view["groups"] for r in g["rows"]]
    potassium = next(r for r in rows if r["name"] == "칼륨")
    assert potassium["empty"] is True and potassium["box"] is None
    hba1c = next(r for r in rows if r["name"] == "HbA1c")
    assert hba1c["empty"] is False and hba1c["box"]["page"] == 2


async def test_v05_a_response_without_confidence_has_no_badge_field(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-05: 신뢰도 필드 없는 응답(별첨2 H). 오류 없이 열리고 confidence 없음"""
    h, case = await started(client, db_session, [record()], 1)
    await confirm(client, h, case)
    docs = (await processing(client, h, case))["docs"]
    res = await client.get(f"{CASES}/{case}/documents/{docs[0]['docRef']}", headers=h)
    assert res.status_code == 200
    rows = [r for g in res.json()["groups"] for r in g["rows"]]
    assert rows and all("confidence" not in r for r in rows)
    timeline = (await client.get(f"{CASES}/{case}/timeline", headers=h)).json()
    events = [e for g in timeline["groups"] for e in g["events"]]
    values = [v for e in events for v in e.get("values") or []]
    assert all("low" not in v for v in values)


async def test_v06_a_failed_part_marks_its_pages_on_that_document_only(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-06: 120쪽 문서의 둘째 파트만 failed, 다른 문서는 성공. 그 문서만 처리 실패와
    (51 ~ 100쪽), 접수 건은 일부 실패(완료 문서 있음 → '일부 문서를…')"""
    bad = AgentJobError("model_invalid_content", "extract", "job-2")
    h, case = await started(client, db_session, [record(), bad], 2)
    await set_detail(
        db_session,
        case,
        "CORRUPT",
        {"code": "model_invalid_content", "failedPages": [{"from": 51, "to": 100}]},
    )
    await confirm(client, h, case)
    body = await processing(client, h, case)
    failed = [d for d in body["docs"] if d["status"] == "failed"]
    assert len(failed) == 1
    assert failed[0]["failedPages"] == [{"from": 51, "to": 100}]
    done = [d for d in body["docs"] if d["status"] == "done"]
    assert len(done) == 1 and done[0]["failedPages"] == []
    assert body["counts"]["done"] == 1 and body["counts"]["failed"] == 1


async def test_v07_summary_stage_too_long_needs_reintake(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-07: 요약 단계 분량 초과. 03.01 재접수 필요 + '문서 분량이 많아 요약하지 못함',
    '사유 보기' → 04.03 화면 C(확인 전에도 사유)"""
    h, case = await started(client, db_session, [record(), record()], 2)
    await confirm(client, h, case)
    await revisions.initial_pass(db_session)
    row = await case_row(db_session, case)
    latest = await db_session.scalar(
        select(SummaryRevision)
        .where(SummaryRevision.case_id == row.id)
        .order_by(SummaryRevision.revision_no.desc())
        .limit(1)
    )
    assert latest is not None
    latest.status = RevisionStatus.FAILED
    latest.error_code = "CONTENT_TOO_LONG"
    latest.sections = None
    await db_session.commit()
    item = await mine(client, h, case)
    assert item["status"] == "NEEDS_REINTAKE"
    assert {"code": "summary_too_long"} in item["meta"]
    assert item["action"]["op"] == "summary"
    job = (await client.get(f"{CASES}/{case}/job", headers=h)).json()
    assert job["summaryTooLong"] is True


async def test_v08_document_stage_too_long_goes_to_0411(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """V-08: 문서 2건 모두 문서 처리 단계 분량 초과(too_many_images). 03.01 재접수
    필요 + '문서 분량이 많아 처리하지 못함', '사유 보기' → 04.11"""
    long = AgentJobError("too_many_images", "parse", "job-v08")
    h, case = await started(client, db_session, [long, long], 2)
    item = await mine(client, h, case)
    assert item["status"] == "NEEDS_REINTAKE"
    assert {"code": "too_long"} in item["meta"]
    assert item["action"]["op"] == "failures"
    body = await processing(client, h, case)
    assert {d["category"] for d in body["docs"]} == {"TOO_LONG"}
    assert {d["failure"] for d in body["docs"]} == {"file"}
