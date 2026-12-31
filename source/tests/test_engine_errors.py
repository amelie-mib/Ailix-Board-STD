"""AI 엔진사 3차 회신 시험 R-01 ~ R-14 (합성, 별첨2 모양)

엔진은 `httpx.MockTransport` 로 흉내 낸다. 60초 다시 조회는 시각을 넘겨 주는 고정
시계로 돌린다(실제로 기다리지 않는다). 파일 이름과 값은 모두 합성이다.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.models.mediup import EngineCopy
from app.services import agent_service, engine, engine_cleanup, engine_errors
from app.services.agent_service import AgentJobError
from app.services.console import jobs as job_rules
from app.services.console import retention as ret
from app.services.summary.locations import parse_additional_values
from tests.test_agent_service import (
    SCHEMA,
    FakeEngine,
    _completed,
    _missing,
    _serve,
    agent,  # noqa: F401  (fixture)
)

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
REQUIRED = {
    "type": "json_schema",
    "json_schema": {
        "name": "summary",
        "schema": {
            "type": "object",
            "properties": {
                "diagnosis": {"type": "string"},
                "visit_date": {"type": "string"},
            },
            "required": ["diagnosis"],
        },
    },
}


# ---------------------------------------------------------------- 결과 읽기(H-1)


def test_r01_reads_the_extract_step_content() -> None:
    """R-01: output[] 은 step 행뿐. extract 행 content 가 결과, additional_values 는
    문자열을 한 번 파싱한다"""
    found = agent_service.read_result(_completed("job-1"), ["file-1"])

    message = found["choices"][0]["message"]
    assert json.loads(message["content"]) == {"patient_name": "가나다"}
    (location,) = parse_additional_values(message["tool_calls"]).values()
    assert location.page == 2
    assert found["engine"] == {"jobId": "job-1", "fileIds": ["file-1"], "flags": []}
    # 파일 이름은 결과에 싣지 않는다
    assert "x.pdf" not in json.dumps(found, ensure_ascii=False)


def test_r02_an_empty_required_value_is_flagged_only_when_the_list_names_it() -> None:
    """R-02: diagnosis 만 비었을 때. 필수 항목 목록이 없는 기본 설치는 표식이 없고,
    목록에 diagnosis 가 있을 때만 REQUIRED_EMPTY(항목 이름만, 값은 없음)"""
    assert engine_errors.required_fields(SCHEMA) == []
    assert engine_errors.required_fields(REQUIRED) == ["diagnosis"]
    values = {"diagnosis": " ", "visit_date": "2026-12-01"}
    assert engine_errors.empty_reason(values, SCHEMA) is None
    assert not engine_errors.empty_result(values, SCHEMA)
    found = engine_errors.empty_reason(values, REQUIRED)
    assert found == engine_errors.Empty(engine_errors.REQUIRED_EMPTY, ("diagnosis",))
    assert found.view() == {"reason": "REQUIRED_EMPTY", "items": ["diagnosis"]}
    filled = {"diagnosis": "합성 진단", "visit_date": ""}
    assert engine_errors.empty_reason(filled, REQUIRED) is None
    # 의료진 화면 상태는 바꾸지 않는다: 표식은 재처리 · 분류와 무관하다
    assert engine_errors.EMPTY_RESULT not in job_rules.CATEGORY_OF
    assert engine_errors.clinician_view("EMPTY_RESULT", "REQUIRED_EMPTY") == (
        engine_errors.UNCHANGED
    )


def test_r03_one_file_without_source_files_uses_the_sent_file() -> None:
    """R-03: 파일이 하나면 source_files 가 생략된다. 요청에 넣은 file_id 로 잇는다"""
    job = _completed("job-1")
    row = job["output"][1]
    extra = json.loads(row["additional_values"])
    extra.pop("source_files")
    row["additional_values"] = json.dumps(extra)

    found = agent_service.read_result(job, ["file-9"])

    assert found["engine"]["fileIds"] == ["file-9"]
    assert found["engine"]["flags"] == []


def test_unexpected_file_and_duplicate_rows_are_flagged() -> None:
    job = _completed("job-1", file_id="file-8")
    job["output"].append(dict(job["output"][1]))

    found = agent_service.read_result(job, ["file-1"])

    assert found["engine"]["flags"] == [
        engine_errors.DUPLICATE_RESULT,
        engine_errors.UNEXPECTED_FILE_ID,
    ]
    assert found["engine"]["fileIds"] == ["file-1"]


def test_r11_completed_without_an_extract_row_is_missing_result() -> None:
    """R-11: completed 인데 extract 행이 없으면 MISSING_RESULT.
    실패로 세고 재처리할 수 있다"""
    job = _completed("job-1")
    job["output"] = job["output"][:1]

    with pytest.raises(AgentJobError) as raised:
        agent_service.read_result(job, ["file-1"])

    verdict = raised.value.verdict()
    assert raised.value.code == engine_errors.MISSING_RESULT
    assert verdict.category == engine_errors.CHECK
    assert job_rules.category(verdict.product) == engine_errors.CHECK
    assert engine_errors.CHECK in job_rules.RETRYABLE
    # content 가 비어도 같다
    job = _completed("job-1")
    job["output"][1]["content"] = None
    with pytest.raises(AgentJobError):
        agent_service.read_result(job, ["file-1"])


# ---------------------------------------------------------------- 판정(H-2, H-3)


async def test_r04_a_failed_job_is_a_system_failure_and_output_is_not_read(
    agent: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-04: 별첨2 A 모양 failed(model_server_error, step extract). 처리 실패, 시스템,
    재처리 가능. output 을 결과로 읽지 않는다"""
    fake = FakeEngine(["model_server_error"])
    _serve(monkeypatch, fake)

    with pytest.raises(AgentJobError) as raised:
        await engine.extract(b"%PDF-1.4 synthetic", SCHEMA)

    verdict = raised.value.verdict()
    assert (raised.value.code, raised.value.step) == ("model_server_error", "extract")
    assert verdict.category == engine_errors.SYSTEM
    assert verdict.product == "ENGINE_UNAVAILABLE"
    assert job_rules.category(verdict.product) == engine_errors.SYSTEM
    assert engine_errors.SYSTEM in job_rules.RETRYABLE
    assert engine.retry_in(raised.value) == 0.0


def test_r05_a_failed_part_marks_its_pages() -> None:
    """R-05(12-15 PO 고침): 작업 하나에 파일(파트) 하나라 '문서 2건 이상 작업 → 확인
    필요, causeUnknown' 규칙은 없다. 파트로 나눈 문서는 실패한 파트의 원본 쪽 범위를
    failedPages 로 남긴다. 읽기 흐름은 test_mediup_worker 의 R-05"""
    found = engine_errors.job("model_invalid_content", "extract").engine()
    assert "causeUnknown" not in found
    # 50쪽씩 나눈 120쪽 문서의 2번째 · 3번째 파트
    assert engine_errors.part_pages(2, 50, 120) == {"from": 51, "to": 100}
    assert engine_errors.part_pages(3, 50, 120) == {"from": 101, "to": 120}
    # 쪽 수를 모르면 파트 끝까지
    assert engine_errors.part_pages(1, 50, None) == {"from": 1, "to": 50}


def test_r06_the_same_code_in_a_one_document_job_is_a_file_problem() -> None:
    """R-06: 문서 1건 작업이면 파일 문제(재처리 불가, 새 접수 안내)"""
    for code, step in (
        ("model_invalid_content", "extract"),
        ("image_content_policy_violation", "extract"),
        ("invalid_request_error", "parse"),
    ):
        verdict = engine_errors.job(code, step)
        assert verdict.category == engine_errors.FILE, code
        assert job_rules.category(verdict.product) == engine_errors.FILE
    assert engine_errors.FILE not in job_rules.RETRYABLE
    # parse 가 아닌 단계의 invalid_request_error 는 연동 오류
    assert engine_errors.job("invalid_request_error", "extract").category == (
        engine_errors.INTEGRATION
    )


def test_r07_timeout_error_depends_on_its_step() -> None:
    """R-07: step system 이면 확인 필요(1시간 방치 작업), 아니면 분량 초과"""
    assert engine_errors.job("timeout_error", "system").category == engine_errors.CHECK
    assert engine_errors.job("timeout_error", "extract").category == (
        engine_errors.TOO_LONG
    )
    assert engine_errors.TOO_LONG not in job_rules.RETRYABLE


def test_r08_a_401_is_split_by_its_code() -> None:
    """R-08: invalid_license 는 라이선스(05.03 바로 조회, 재처리 막음),
    invalid_api_key 는 연동 오류(05.03 조회 없음). HTTP 상태로 가르지 않는다"""
    license_ = engine_errors.gateway(401, "invalid_license")
    key = engine_errors.gateway(401, "invalid_api_key")

    assert (license_.category, license_.recheck_license) == (
        engine_errors.LICENSE,
        True,
    )
    assert (key.category, key.recheck_license) == (engine_errors.INTEGRATION, False)
    for verdict in (license_, key):
        assert verdict.category not in job_rules.RETRYABLE
    # 게이트웨이 server_error(503)도 05.03 을 바로 다시 조회한다
    assert engine_errors.gateway(503, "server_error").recheck_license


def test_r09_codes_are_compared_as_received() -> None:
    """R-09: 대문자 MODEL_SERVER_ERROR 는 표에 없는 값이라 확인 필요"""
    assert engine_errors.job("MODEL_SERVER_ERROR", "extract").category == (
        engine_errors.CHECK
    )
    assert engine_errors.gateway(502, "BACKEND_ERROR").category == engine_errors.CHECK
    assert job_rules.category("SOMETHING_NEW") == engine_errors.CHECK
    # 작업 계층 server_error 는 확인 필요, 게이트웨이 server_error 는 시스템
    assert engine_errors.job("server_error", None).category == engine_errors.CHECK
    assert engine_errors.gateway(503, "server_error").category == engine_errors.SYSTEM


def test_no_response_is_judged_without_a_body() -> None:
    """본문 없는 5xx · 504 · 연결 시간 초과는 응답 없음(H-5)"""
    request = httpx.Request("POST", "https://engine.test/v2/responses")
    bare = httpx.HTTPStatusError(
        "x", request=request, response=httpx.Response(502, request=request)
    )
    coded = httpx.HTTPStatusError(
        "x",
        request=request,
        response=httpx.Response(
            502, request=request, json={"error": {"code": "backend_error"}}
        ),
    )
    assert engine_errors.is_no_response(bare)
    assert engine_errors.is_no_response(httpx.ConnectTimeout("x"))
    assert not engine_errors.is_no_response(coded)
    assert engine_errors.of_error(bare).category == engine_errors.NO_RESPONSE
    assert engine_errors.of_error(coded).category == engine_errors.SYSTEM


def test_an_upload_without_a_code_keeps_the_file_rules() -> None:
    request = httpx.Request("POST", "https://engine.test/v2/files")
    for status, product in ((413, "CORRUPT"), (415, "UNSUPPORTED"), (422, "CORRUPT")):
        error = httpx.HTTPStatusError(
            "x", request=request, response=httpx.Response(status, request=request)
        )
        verdict = engine_errors.of_error(error)
        assert (verdict.category, verdict.product) == (engine_errors.FILE, product)


# ---------------------------------------------------------------- 다시 올리기(R-14)


async def test_r14_a_deleted_input_file_is_uploaded_again(
    agent: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-14: input_file_deleted 면 MENINBLOX 원본에서 다시 올려 새 작업을 만든다"""
    fake = FakeEngine(["input_file_deleted", "completed"])
    _serve(monkeypatch, fake)

    with engine.copies() as kept:
        result = await engine.extract(b"%PDF-1.4 synthetic", SCHEMA)

    assert fake.seen.count("POST /v2/files") == 2
    assert len(fake.jobs) == 2
    assert result["engine"] == {"jobId": "job-2", "fileIds": ["file-2"], "flags": []}
    # 두 파일 모두 파생 작업까지 지운다
    assert sorted(r["fileId"] for r in kept) == ["file-1", "file-2"]


async def test_a_case_under_deletion_is_not_uploaded_again(
    agent: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """삭제 요청이 진행 중인 접수 건은 다시 올리지 않고 줄로 돌려보내지도 않는다"""
    fake = FakeEngine(["input_file_deleted", "completed"])
    _serve(monkeypatch, fake)

    with engine.held(), pytest.raises(AgentJobError) as raised:
        await engine.extract(b"%PDF-1.4 synthetic", SCHEMA)

    assert raised.value.code == engine_errors.INPUT_FILE_DELETED
    assert fake.seen.count("POST /v2/files") == 1
    assert engine.retry_in(raised.value) is None


# ---------------------------------------------------------------- 삭제 증거(R-13)


def _copy(state: str = agent_service.CHECKING) -> EngineCopy:
    row = EngineCopy(
        document_id=1,
        reading_id=None,
        file_id="file-1",
        job_ids=["job-1"],
        state=state,
        purged_response_ids=["job-1", "job-0"],
        created_at=NOW,
        tried_at=NOW,
        attempts=1,
    )
    row.due_at = NOW + engine_cleanup.settle()
    return row


def _engine_row(row: EngineCopy) -> dict[str, Any]:
    """03.08 엔진 저장소 행. 원본 파일과 AI 결과는 이미 지웠다"""
    part = {
        "state": {
            agent_service.DELETED: "deleted",
            agent_service.CHECKING: "checking",
        }.get(row.state, "failed"),
        "derivedCountBefore": 2,
        "purgedResponseIds": row.purged_response_ids,
        "recheck": (
            {"at": row.recheck_at.isoformat(), "totalCount": row.recheck_total}
            if row.recheck_at
            else None
        ),
        "conversationsDeleted": None,
    }
    deleted = {"state": ret.DELETED}
    out = {ret.ORIGINAL: deleted, ret.AI_RESULT: deleted, ret.CHAT: deleted}
    return ret._engine_row(part, out)


async def test_r13_recheck_settles_the_deletion(
    agent: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-13: purged 2건 뒤 다시 조회가 404(code null)면 완료, total_count 1 이면 일부
    실패(다시 지운다), 409 derived_jobs_limit_exceeded 면 일부 실패"""
    answers = {
        "file-1": _missing(),
        "file-2": httpx.Response(
            200,
            json={
                "object": "list",
                "total_count": 1,
                "data": [{"id": "job-3", "status": "completed", "created_at": 1}],
            },
        ),
    }

    def serve(request: httpx.Request) -> httpx.Response:
        return answers[request.url.path.split("/")[-2]]

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: real(*a, transport=httpx.MockTransport(serve), **k),
    )
    found = await agent_service.agent_service.recheck(["file-1", "file-2"])
    assert [f["totalCount"] for f in found] == [0, 1]

    later = NOW + timedelta(seconds=60)
    gone, left = _copy(), _copy()
    engine_cleanup.apply_recheck(gone, found[0], later)
    engine_cleanup.apply_recheck(left, found[1], later)

    assert (gone.state, gone.recheck_total, gone.due_at) == (
        agent_service.DELETED,
        0,
        None,
    )
    assert _engine_row(gone)["state"] == ret.DELETED
    assert _engine_row(gone)["recheck"] == {"at": later.isoformat(), "totalCount": 0}
    assert left.state == agent_service.FAILED
    assert left.code == engine_cleanup.DERIVED_LEFT
    assert left.due_at is not None and left.due_at > later
    assert _engine_row(left)["state"] == ret.FAILED

    # 409: 지우기를 다시 내지 않고 일부 실패
    limit = _copy(agent_service.FAILED)
    engine_cleanup.apply_purge(
        limit,
        {"state": agent_service.FAILED, "code": agent_service.LIMIT_EXCEEDED},
        later,
    )
    assert _engine_row(limit)["state"] == ret.FAILED


def test_the_recheck_waits_for_the_index_cleanup() -> None:
    """지운 직후에는 색인이 잠깐 보일 수 있어 정한 시간 뒤에 다시 조회한다.
    조회하지 못하면 다시 기다린다"""
    row = _copy()
    assert row.due_at == NOW + timedelta(seconds=60)
    engine_cleanup.apply_recheck(row, {"totalCount": None, "code": "500"}, NOW)
    assert row.state == agent_service.CHECKING
    assert row.due_at == NOW + timedelta(seconds=60)


def test_the_engine_row_follows_the_first_finished_class() -> None:
    """엔진 행은 원본 파일 · AI 결과 · 대화 중 먼저 끝나는 종류와 함께 실행한다"""
    due = NOW + timedelta(days=3)
    out = {
        ret.ORIGINAL: {"state": ret.PURGE_PENDING, "due": NOW + timedelta(days=30)},
        ret.AI_RESULT: {"state": ret.PURGE_PENDING, "due": due},
        ret.CHAT: {"state": ret.PURGE_PENDING, "due": NOW + timedelta(days=9)},
    }
    row = ret._engine_row(None, out)
    assert row["due"] == due
    assert row["purgedResponseIds"] == [] and row["recheck"] is None
    checking = ret._engine_row({"state": "checking", "dueAt": "x"}, out)
    assert checking["state"] == ret.ENGINE_CHECKING
    mixed = ret._engine_row({"state": "check", "error": "ENGINE_MIXED_CASE"}, out)
    assert mixed["state"] == ret.CHECK_REQUIRED


def _cell(value: str) -> dict[str, object]:
    """엔진 값 한 칸. 빈 값에도 쪽과 좌표가 붙어 온다(별첨2 H)"""
    box = [{"x": 0.1, "y": 0.1}] * 4
    return {"_value": value, "page": 1, "coordinates": box}


def test_r15_r16_empty_reasons_are_told_apart_by_the_value_only() -> None:
    """R-15: 이름과 생년월일을 포함해 모든 값이 빔 → ALL_EMPTY. R-16: 이름과
    생년월일만 있고 나머지 빔 → CONTENT_EMPTY. 좌표가 있어도 _value 로만 판단한다.
    한 작업에 사유는 하나(ALL_EMPTY > CONTENT_EMPTY > REQUIRED_EMPTY)"""
    blank = _cell("")
    head = {
        "patient_name": blank,
        "birth_date": blank,
        "document_type": blank,
        "__loc__": "record_headers[0]",
    }
    all_empty = {"record_headers": [head], "diagnoses": [{"name": blank}]}
    named = {**head, "patient_name": _cell("합성 환자"), "birth_date": _cell("1950")}
    content = {"record_headers": [named], "diagnoses": [{"name": blank}]}
    schema = {"json_schema": {"schema": {"required": ["diagnoses"]}}}

    found = engine_errors.empty_reason(all_empty, schema)
    assert found == engine_errors.Empty(engine_errors.ALL_EMPTY)
    found = engine_errors.empty_reason(content, schema)
    assert found == engine_errors.Empty(engine_errors.CONTENT_EMPTY)
    assert engine_errors.empty_reason({}, {}) == engine_errors.Empty("ALL_EMPTY")
    # 요약 항목이 하나라도 있으면 CONTENT_EMPTY 가 아니다. 필수 항목만 비면 REQUIRED
    partly = {**content, "plans": [{"text": _cell("합성 계획")}]}
    found = engine_errors.empty_reason(partly, schema)
    assert found == engine_errors.Empty(engine_errors.REQUIRED_EMPTY, ("diagnoses",))
    assert engine_errors.empty_reason(partly, {}) is None
    # 04.02 '의료진 화면'
    assert engine_errors.clinician_view("EMPTY_RESULT", "ALL_EMPTY") == "EXCLUDED"
    assert engine_errors.clinician_view("EMPTY_RESULT", "CONTENT_EMPTY") == (
        "NO_CONTENT"
    )
    assert engine_errors.clinician_view("DUPLICATE_RESULT", None) == "UNCHANGED"
