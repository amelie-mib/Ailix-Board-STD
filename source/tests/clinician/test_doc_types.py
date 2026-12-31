"""문서 유형 9개(12-15 PO B안)와 04.07 원문 칩 3개 · 유형별 묶음

스키마 1.1 description, 서버 · 화면 유형 목록 일치, 9개 값의 화면 이름과
요약 포함 · 제외, 목록 밖 값, API-CLN-03 scope · counts, 처리 실패 진료 기록,
질문 범위. 문서와 엔진 응답은 모두 합성이다.
실제 엔진 분류 정확도는 협력사 서버 시험에서 본다.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import DocumentDecision, DocumentReading, ReadingStatus
from app.services import clock
from app.services.agent_service import AgentJobError
from app.services.mediup import doc_types, forms, status, type_reports
from app.services.mediup import question_search as search
from tests.clinician.cases_helpers import CASES, case_row, record
from tests.clinician.test_summary import ready_case
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)

ROOT = Path(__file__).parent.parent.parent / "app"
KO = json.loads((ROOT / "i18n" / "ko.json").read_text("utf-8"))
EN = json.loads((ROOT / "i18n" / "en.json").read_text("utf-8"))

# 지시 1절 description 그대로
DESCRIPTION = (
    "Kind of document. Output only one of the following values. "
    "referral_letter: 진료의뢰서(요양급여의뢰서, 전원소견서, 진료회송서). "
    "medical_opinion: 소견서·진단서(소견서, 진단서). "
    "outpatient_note: 외래기록(초진기록, 재진기록, 외래 경과기록). "
    "discharge_summary: 퇴원요약지(퇴원기록). "
    "operative_note: 수술기록지(수술기록, 시술기록). "
    "lab_result: 검사결과지(진단검사, 병리검사, 기능검사 결과). "
    "imaging_report: 영상판독지(CT, MRI, 초음파, X선 판독 소견). "
    "clinical_other: 그 밖의 진료기록(입원 경과기록, 응급실 기록, 간호기록, 처방전, "
    "투약 내역). "
    "other: 진료 기록이 아닌 문서(동의서, 행정·보험·청구 서류, 안내문)."
)

# 값, 화면 이름, 요약 포함 — 04.07 ⑨-1 순서
EXPECTED = [
    ("referral_letter", "진료의뢰서", True),
    ("medical_opinion", "소견서·진단서", True),
    ("outpatient_note", "외래기록", True),
    ("discharge_summary", "퇴원요약지", True),
    ("operative_note", "수술기록지", True),
    ("lab_result", "검사결과지", True),
    ("imaging_report", "영상판독지", True),
    ("clinical_other", "그 밖의 진료기록", True),
    ("other", "요약 제외 문서", False),
]


def _description() -> str:
    form = forms.current()
    found = form.definition["json_schema"]["schema"]["properties"]["record_headers"]
    value: str = found["items"]["properties"]["document_type"]["description"]
    return value


def test_schema_1_1_carries_the_nine_types_description() -> None:
    assert forms.CURRENT == "1.1"
    assert _description() == DESCRIPTION
    # 엔진에 보내는 추출 스키마에도 그대로 실린다
    assert DESCRIPTION in json.dumps(forms.current().extraction(), ensure_ascii=False)
    # 1.0 판은 그대로(판은 불변). 1.0 으로 읽은 문서는 다시 처리해야 새 유형이 붙는다
    assert "outpatient_note" not in json.dumps(forms.entry("1.0").definition)  # type: ignore[union-attr]
    assert type_reports.TYPES_BY_SCHEMA["1.1"] == doc_types.TYPES


def test_server_and_screen_read_the_same_type_list() -> None:
    js = (ROOT / "static" / "js" / "doc-types.js").read_text("utf-8")
    body = js[js.index("const KEYS = {") : js.index("};", js.index("const KEYS = {"))]
    assert tuple(re.findall(r"^\s+(\w+): \[", body, re.M)) == doc_types.TYPES
    assert [t for t, _, _ in EXPECTED] == list(doc_types.TYPES)
    # 화면 쪽 유형 목록은 doc-types.js 한 곳에만 있다
    for path in (ROOT / "static" / "js").rglob("*.js"):
        if path.name == "doc-types.js":
            continue
        assert "'mediup.doctype." not in path.read_text("utf-8"), path


@pytest.mark.parametrize(("value", "name", "summarized"), EXPECTED)
def test_each_type_has_its_name_members_and_summary_use(
    value: str, name: str, summarized: bool
) -> None:
    assert KO[doc_types.label_key(value)] == name
    assert EN[doc_types.label_key(value)]
    assert (
        KO[f"mediup.doctype_members.{value}"] and EN[f"mediup.doctype_members.{value}"]
    )
    assert doc_types.summarized(value) is summarized


def test_no_type_name_says_gita() -> None:
    names = [v for k, v in KO.items() if k.startswith("mediup.doctype.")]
    assert len(names) == 9 and all("기타" not in v for v in names)


def test_an_unknown_value_reads_as_other_clinical_record() -> None:
    assert doc_types.canonical("consent_form") == doc_types.CLINICAL_OTHER
    assert doc_types.canonical(None) == doc_types.CLINICAL_OTHER
    assert KO[doc_types.label_key("consent_form")] == "그 밖의 진료기록"
    assert doc_types.summarized("consent_form") is True


def _results() -> list[object]:
    """외래기록 2건(작성일 다름) · 목록 밖 값 · 요약 제외 문서 · 처리 실패 · 유형을 아는
    확인 불가 · 퇴원요약지 각 1건. 퇴원요약지는 시험에서 다른 환자 문서로 뺀다"""
    newer = record(document_type="outpatient_note")
    older = record(document_type="outpatient_note")
    message = older["choices"][0]["message"]
    message["content"] = message["content"].replace("2026-08-21", "2026-03-02")
    return [
        newer,
        record(document_type="admin_notice_x"),
        record(document_type="other"),
        AgentJobError("model_invalid_content", "extract", "job-dt-1"),
        older,
        record(document_type="lab_result", located=False, name="", birth=""),
        record(document_type="discharge_summary"),
    ]


@pytest.mark.asyncio
async def test_chip_counts_and_scope_filter(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """③ 네 칩은 겹치지 않고 합이 전체(12-16 PO B-1, A-2)

    처리 실패 진료 기록과 유형을 아는 확인 불가 문서는 미분류다. 다른 환자 문서는 행과
    건수에서 빠진다. 처리 실패면 type 은 null 이다.
    """
    h, case = await ready_case(client, db_session, _results())
    row = await case_row(db_session, case)
    snap = await status.snapshot(db_session, row)
    moved = next(m for m in snap.members if m.document_type == "discharge_summary")
    # 의료진이 다른 환자 문서로 뺀 문서(12-16 PO A-2)
    db_session.add(
        DocumentDecision(
            case_id=row.id,
            document_id=moved.slot.id,
            include=False,
            reason_code="WRONG_PATIENT",
            by_ref="doc01",
            at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    res = await client.get(f"{CASES}/{case}/documents", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    rows = body["items"]
    assert moved.slot.public_id not in {r["docRef"] for r in rows}
    assert body["counts"] == {
        "all": 6,
        "included": 3,
        "excluded": 1,
        "unclassified": 2,
    }
    counts = body["counts"]
    assert (
        counts["all"]
        == counts["included"] + counts["excluded"] + counts["unclassified"]
    )
    assert len(rows) == counts["all"]
    assert {r["scope"] for r in rows} == {"included", "excluded", "unclassified"}
    # 다른 환자 문서(퇴원요약지)는 이 환자의 원문 목록에 없다
    assert "discharge_summary" not in {r["type"] for r in rows}
    by_type = {r["type"]: r for r in rows if r["status"] not in ("failed",)}
    failed = [r for r in rows if r["status"] == "failed"]
    assert failed and failed[0]["scope"] == "unclassified" and failed[0]["type"] is None
    unverified = by_type["lab_result"]
    assert unverified["status"] == "unverified"
    assert unverified["scope"] == "unclassified"
    # 목록 밖 값은 받은 그대로 싣고 요약 포함으로 센다
    assert by_type["admin_notice_x"]["scope"] == "included"
    assert by_type["other"]["scope"] == "excluded"
    assert by_type["other"]["status"] == "other"
    assert all("pages" in r for r in rows)
    unc = (
        await client.get(f"{CASES}/{case}/documents?scope=UNCLASSIFIED", headers=h)
    ).json()
    assert {r["status"] for r in unc["items"]} == {"failed", "unverified"}

    inc = (
        await client.get(f"{CASES}/{case}/documents?scope=INCLUDED", headers=h)
    ).json()
    exc = (
        await client.get(f"{CASES}/{case}/documents?scope=EXCLUDED", headers=h)
    ).json()
    assert {r["scope"] for r in inc["items"]} == {"included"} and len(inc["items"]) == 3
    assert [r["type"] for r in exc["items"]] == ["other"]
    # 건수는 scope · 검색어와 관계없이 접수 건 전체 기준
    assert inc["counts"] == exc["counts"] == body["counts"]
    searched = await client.get(
        f"{CASES}/{case}/documents?q=없는검색어&scope=INCLUDED", headers=h
    )
    assert searched.json()["items"] == []
    assert searched.json()["counts"] == body["counts"]
    bad = await client.get(f"{CASES}/{case}/documents?scope=other", headers=h)
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_processing_document_moves_to_its_type_when_done(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑪ 처리 중 문서는 미분류(type null)이고, 처리가 끝나면 그 유형 묶음으로 간다"""
    h, case = await ready_case(client, db_session, _results())
    snap = await status.snapshot(db_session, await case_row(db_session, case))
    moving = next(m for m in snap.members if m.document_type == "admin_notice_x")
    assert moving.reading is not None
    reading_id = moving.reading.id
    ref = moving.slot.public_id

    async def row(state: ReadingStatus) -> dict[str, object]:
        reading = await db_session.get(type(moving.reading), reading_id)
        assert reading is not None
        reading.status = state
        await db_session.commit()
        res = await client.get(f"{CASES}/{case}/documents", headers=h)
        assert res.status_code == 200, res.text
        body = res.json()
        counts = body["counts"]
        assert counts["all"] == sum(
            counts[k] for k in ("included", "excluded", "unclassified")
        )
        return next(r for r in body["items"] if r["docRef"] == ref)

    running = await row(ReadingStatus.RUNNING)
    assert running["status"] == "processing"
    assert running["scope"] == "unclassified" and running["type"] is None
    assert running["openable"] is False
    done = await row(ReadingStatus.DONE)
    assert done["status"] == "done"
    assert done["scope"] == "included" and done["type"] == "admin_notice_x"


@pytest.mark.asyncio
async def test_other_documents_stay_out_of_the_question_scope(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """other 만 요약과 질문 범위에서 빠진다. 목록 밖 값 · 외래기록은 들어간다"""
    h, case = await ready_case(client, db_session, _results())
    snap = await status.snapshot(db_session, await case_row(db_session, case))
    types = {m.slot.public_id: m.document_type for m in snap.members}
    scope = search.eligible(snap)
    assert "other" not in {types[ref] for ref in scope}
    assert {types[ref] for ref in scope} == {
        "outpatient_note",
        "admin_notice_x",
        "discharge_summary",
    }
    excluded = [m for m in snap.members if m.document_type == "other"]
    assert excluded and excluded[0].reason_code == status.OTHER_DOCUMENT_TYPE


@pytest.mark.asyncio
async def test_engine_job_failure_is_only_a_processing_failure(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """'항목 추출 실패' 상태는 없다(12-16 PO, Figma 04.02a ⑥-1 · 04.08 ⑧-2 · 06.01 ⑩).
    엔진 작업이 결과 없이 끝나면(MISSING_RESULT) 문서 처리 실패로만 센다"""
    h, case = await ready_case(
        client,
        db_session,
        [record(), AgentJobError("MISSING_RESULT", "extract", "job-mr-1")],
    )
    panel = (
        await client.get(f"{CASES}/{case}/processing?screen=04.02a", headers=h)
    ).json()
    statuses = sorted(d["status"] for d in panel["docs"])
    assert statuses == ["done", "failed"]
    assert all(d["extract"] is None for d in panel["docs"])
    listed = (await client.get(f"{CASES}/{case}/documents", headers=h)).json()
    failed = [r for r in listed["items"] if r["status"] == "failed"]
    assert len(failed) == 1 and failed[0]["scope"] == "unclassified"
    assert all(r["extract"] != "failed" for r in listed["items"])
    timeline = (await client.get(f"{CASES}/{case}/timeline", headers=h)).json()
    assert "extractFailed" not in timeline
    text = json.dumps([panel, listed, timeline], ensure_ascii=False)
    assert "extract_failed" not in text


@pytest.mark.asyncio
async def test_old_extract_failed_reading_shows_as_no_items(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """그 전 경로가 남긴 읽기의 extract_status=failed 는 '추출 항목 없음'으로 보인다.
    '항목 추출 실패' 행은 없다"""
    h, case = await ready_case(client, db_session)
    row = await case_row(db_session, case)
    snap = await status.snapshot(db_session, row)
    reading = snap.members[0].reading
    assert reading is not None
    reading.extract_status = "failed"
    await db_session.commit()
    panel = (
        await client.get(f"{CASES}/{case}/processing?screen=04.02a", headers=h)
    ).json()
    assert sorted(d["status"] for d in panel["docs"]) == ["done", "extract_empty"]
    row = next(d for d in panel["docs"] if d["status"] == "extract_empty")
    assert row["extract"] == "empty"
    # 원문을 열 수 있는지는 공용 판정(status.openable: 추출 ok 만)을 따른다
    assert row["openable"] is False


@pytest.mark.asyncio
async def test_document_numbers_follow_the_first_reading_and_never_move(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """12-22 PO: '{종류} {번호}'의 번호는 처음 읽은 순서이고 바뀌지 않는다

    뺀 문서의 번호는 비우고, 뒤에 읽은 문서는 목록 앞자리여도 다음 번호를 받는다.
    """
    h, case = await ready_case(
        client, db_session, [record(document_type="outpatient_note") for _ in range(3)]
    )
    row = await case_row(db_session, case)
    members = (await status.snapshot(db_session, row)).members
    first, second, third = members
    start = max(clock.aware(m.slot.received_at) for m in members)  # type: ignore[arg-type]
    # 읽기가 끝난 순서: 셋째 → 둘째 → 첫째
    for minute, member in enumerate((third, second, first)):
        assert member.reading is not None
        member.reading.finished_at = start + timedelta(minutes=minute + 1)
    first.reading.status = ReadingStatus.RUNNING  # type: ignore[union-attr]
    await db_session.commit()

    async def numbers() -> dict[str, int]:
        body = (await client.get(f"{CASES}/{case}/documents", headers=h)).json()
        return {r["docRef"]: r["typeNo"] for r in body["items"]}

    before = await numbers()
    assert before[third.slot.public_id] == 1 and before[second.slot.public_id] == 2
    assert before[first.slot.public_id] is None

    first.reading.status = ReadingStatus.DONE  # type: ignore[union-attr]
    db_session.add(
        DocumentDecision(
            case_id=row.id,
            document_id=third.slot.id,
            include=False,
            reason_code="WRONG_PATIENT",
            by_ref="doc01",
            at=datetime.now(UTC),
        )
    )
    await db_session.commit()

    assert await numbers() == {second.slot.public_id: 2, first.slot.public_id: 3}


async def _two_outpatient_notes(
    client: AsyncClient, db: AsyncSession
) -> tuple[dict[str, str], str, list[status.Member]]:
    """같은 종류 문서 두 건. 첫째가 먼저 읽기를 마쳤다"""
    h, case = await ready_case(
        client, db, [record(document_type="outpatient_note") for _ in range(2)]
    )
    row = await case_row(db, case)
    members = (await status.snapshot(db, row)).members
    start = max(clock.aware(m.slot.received_at) for m in members)  # type: ignore[arg-type]
    for minute, member in enumerate(members):
        assert member.reading is not None
        member.reading.finished_at = start + timedelta(minutes=minute + 1)
    await db.commit()
    return h, case, members


async def _numbers(client: AsyncClient, h: dict[str, str], case: str) -> dict[str, int]:
    body = (await client.get(f"{CASES}/{case}/documents", headers=h)).json()
    return {r["docRef"]: r["typeNo"] for r in body["items"]}


@pytest.mark.asyncio
async def test_reading_the_same_source_again_elsewhere_keeps_the_numbers(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """12-22 PO: 같은 원본을 다른 접수 건에서 다시 읽어도 옛 접수 건의 번호는 그대로

    읽기 스키마가 바뀐 뒤 다른 접수 건이 첫째 원본을 다시 읽으면 그 원본의 가장
    최근 읽기는 나중에 끝난 것이 된다. 번호는 첫 끝난 읽기로 정해 바뀌지 않는다.
    """
    h, case, (first, second) = await _two_outpatient_notes(client, db_session)
    before = await _numbers(client, h, case)
    assert before == {first.slot.public_id: 1, second.slot.public_id: 2}
    old = first.reading
    assert old is not None and old.finished_at is not None
    db_session.add(
        DocumentReading(
            public_id=str(uuid4()),
            document_id=old.document_id,
            schema_name=old.schema_name,
            schema_version=old.schema_version,
            extraction_hash=f"{old.extraction_hash}-next",
            engine=old.engine,
            status=ReadingStatus.DONE,
            values=old.values,
            locations=old.locations,
            extract_status=old.extract_status,
            finished_at=clock.aware(old.finished_at) + timedelta(hours=1),
        )
    )
    await db_session.commit()
    row = await case_row(db_session, case)
    snap = await status.snapshot(db_session, row)
    assert {m.slot.public_id: m.reading.extraction_hash for m in snap.members}[  # type: ignore[union-attr]
        first.slot.public_id
    ].endswith("-next")
    assert await _numbers(client, h, case) == before


@pytest.mark.asyncio
async def test_stored_numbers_win_and_keep_numbers_saves_what_the_screen_shows(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """12-22 PO: 접수 건에 저장한 번호가 있으면 그 번호를 쓴다(승인 때 저장)"""
    h, case, (first, second) = await _two_outpatient_notes(client, db_session)
    row = await case_row(db_session, case)
    snap = await status.snapshot(db_session, row)
    status.keep_numbers(snap)
    await db_session.commit()
    kept = {
        m.slot.public_id: (m.slot.doc_number, m.slot.doc_number_kind)
        for m in snap.members
    }
    assert kept == {
        first.slot.public_id: (1, "outpatient_note"),
        second.slot.public_id: (2, "outpatient_note"),
    }
    # 저장한 번호가 계산한 순서보다 앞선다
    first.slot.doc_number, second.slot.doc_number = 2, 1
    await db_session.commit()
    assert await _numbers(client, h, case) == {
        first.slot.public_id: 2,
        second.slot.public_id: 1,
    }
    # 종류가 바뀐 저장 번호는 쓰지 않고 그 종류의 다음 번호를 받는다
    first.slot.doc_number_kind = "lab_result"
    await db_session.commit()
    assert await _numbers(client, h, case) == {
        first.slot.public_id: 2,
        second.slot.public_id: 1,
    }
