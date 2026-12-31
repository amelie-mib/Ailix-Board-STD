"""의료진 03.03 환자 확인 · 03.04 혼입 차단 · 03.05 삭제 · 재접수 서버 시험

TEST-A26-0303 · 0304 · 0305. 계정, 문서, 엔진 응답은 모두 합성이다.
"""

import httpx
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.mediup import CaseDeletionRequest
from tests.clinician.cases_helpers import (
    CASES,
    V2,
    case_row,
    confirm,
    person,
    read,
    record,
    signed_in,
    two_records,
    upload,
)
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    HOST,
    console_env,
)
from tests.mediup.test_intake_api import FILENAME, _pdf

INTAKE = HOST + "/api/v1/clinician/intake"


async def events(db: AsyncSession, name: str) -> list[dict[str, object]]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if (r.detail or {}).get("event") == name]


def mixed() -> list[object]:
    return [record(), record(name="박합성", birth="1971-08-02")]


async def staff_intake(
    client: AsyncClient, h: dict[str, str], assignee: str, tag: str
) -> str:
    res = await client.post(
        V2,
        json={
            "uploads": [{"uploadKey": "k0"}, {"uploadKey": "k1"}],
            "assigneeId": assignee,
        },
        headers={**h, "Idempotency-Key": f"staff-{tag}"},
    )
    assert res.status_code == 201, res.text
    case_id: str = res.json()["caseId"]
    for key in ("k0", "k1"):
        put = await client.put(
            f"{V2}/{case_id}/uploads/{key}",
            files=[("files", (FILENAME, _pdf(tag + key), "application/pdf"))],
            headers=h,
        )
        assert put.status_code == 201, put.text
    return case_id


# ---------------------------------------------------------------- 03.03


async def test_results_stay_closed_until_both_identifiers_are_confirmed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0303: 확인 전 요약 403. 대조 값은 이름 · 생년월일 · 파일명 · 쪽만"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    blocked = await client.get(f"{V2}/{case}/patient", headers=h)
    assert blocked.status_code == 403, blocked.text
    view = (await client.get(f"{V2}/{case}/identity", headers=h)).json()
    assert view["status"] == "confirmable"
    assert view["patient"]["name"] == "김합성"
    assert view["patient"]["birthDate"] == "1960-01-02"
    for doc in view["documents"]:
        assert set(doc) >= {"fileName", "patientName", "birthDate", "page"}
        assert "text" not in doc and "thumbnail" not in doc
    # 확인 방법 없이 보낸 직접 요청은 서버가 막는다
    bad = await client.post(
        f"{V2}/{case}/identity-checks",
        json={"method": "", "documentSetVersion": view["documentSetVersion"]},
        headers=h,
    )
    assert bad.status_code == 400, bad.text
    await confirm(client, h, case)
    logged = await events(db_session, "PATIENT_CONFIRM")
    assert logged and logged[-1]["confirmedCount"] == 2
    assert "김합성" not in str(logged)


async def test_registration_number_can_be_cleared_before_the_check(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑬ ⑭: 등록번호를 지우면 카드에 '지움'과 행위자 · 시각, 감사 REGNO_CLEARED"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    res = await client.post(
        V2,
        json={
            "uploads": [{"uploadKey": "k0"}],
            "mrn": "0012345",
            "visitDate": "2026-12-15",
        },
        headers={**h, "Idempotency-Key": "reg-1"},
    )
    case = res.json()["caseId"]
    put = await client.put(
        f"{V2}/{case}/uploads/k0",
        files=[("files", (FILENAME, _pdf("reg"), "application/pdf"))],
        headers=h,
    )
    assert put.status_code == 201, put.text
    await read([record()])
    reg = (await client.get(f"{CASES}/{case}/registration", headers=h)).json()
    assert reg["mrn"] == "0012345" and reg["visitDate"] == "2026-12-15"
    assert reg["route"] == "direct" and reg["cleared"] is None
    cleared = await client.post(f"{CASES}/{case}/registration/clear", headers=h)
    assert cleared.status_code == 200, cleared.text
    body = cleared.json()
    assert body["mrn"] is None and body["cleared"]["name"] == "김의료"
    again = (await client.get(f"{CASES}/{case}/registration", headers=h)).json()
    assert again["cleared"]["name"] == "김의료"
    assert (await case_row(db_session, case)).patient_mrn is None
    assert await events(db_session, "REGNO_CLEARED")
    await confirm(client, h, case)
    late = await client.post(f"{CASES}/{case}/registration/clear", headers=h)
    assert late.status_code == 409


async def test_registration_is_for_the_assigned_clinician(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.03 은 의료진 화면. 문서접수 · 다른 의료진은 등록 정보를 못 본다"""
    await person(db_session, "doc01", "김의료")
    await person(db_session, "doc02", "이의료")
    await person(db_session, "int01", "정접수", role="intake", position=None)
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    other = await signed_in(client, "doc02")
    assert (
        await client.get(f"{CASES}/{case}/registration", headers=other)
    ).status_code == 404
    staff = await signed_in(client, "int01")
    assert (
        await client.get(f"{CASES}/{case}/registration", headers=staff)
    ).status_code == 404


# ---------------------------------------------------------------- 03.04


async def test_a_mixed_case_is_blocked_everywhere(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0304: 불일치 1건이면 확인 · 요약 · 원문을 막고 차단 조회를 남긴다"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(mixed())
    view = (await client.get(f"{V2}/{case}/identity", headers=h)).json()
    assert view["status"] == "blocked"
    assert [d["identity"] for d in view["documents"]].count("mismatch") >= 1
    attest = await client.post(
        f"{V2}/{case}/identity-checks",
        json={"method": "attest", "documentSetVersion": view["documentSetVersion"]},
        headers=h,
    )
    assert attest.status_code == 403
    for path in ("patient", "documents"):
        res = await client.get(f"{V2}/{case}/{path}", headers=h)
        assert res.status_code == 403, (path, res.text)
    rows = await db_session.scalars(select(AuditEvent))
    assert any((r.detail or {}).get("event") == "PATIENT_MISMATCH_VIEW" for r in rows)
    # 불일치 값을 접수 건의 환자 값에 반영하지 않는다
    row = await case_row(db_session, case)
    assert row.patient_name is None


async def test_intake_staff_see_only_their_blocked_cases(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.04: 문서접수는 자기가 접수한 차단 건의 식별값만. 남의 건 404, 차단 전 409"""
    doc = await person(db_session, "doc01", "김의료")
    await person(db_session, "int01", "정접수", role="intake", position=None)
    await person(db_session, "int02", "한접수", role="intake", position=None)
    h = await signed_in(client, "int01")
    blocked = await staff_intake(client, h, doc.subject, "b")
    await read(mixed())
    fine = await staff_intake(client, h, doc.subject, "f")
    await read(two_records())
    res = await client.get(f"{INTAKE}/cases/{blocked}/identity", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "blocked" and body["auto"] is False
    assert {d["patientName"] for d in body["documents"]} == {"김합성", "박합성"}
    assert (
        await client.get(f"{INTAKE}/cases/{fine}/identity", headers=h)
    ).status_code == 409
    other = await signed_in(client, "int02")
    assert (
        await client.get(f"{INTAKE}/cases/{blocked}/identity", headers=other)
    ).status_code == 404


# ---------------------------------------------------------------- 03.05


async def test_removal_view_lists_files_pages_and_results(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """④ 문서 표는 파일 · 쪽 수 · 처리 결과. 이름 · 생년월일 열은 없다"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(mixed())
    res = await client.get(f"{CASES}/{case}/removal", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["identity"] == "blocked" and body["canDelete"] is True
    assert sorted(d["result"] for d in body["documents"]) == ["match", "mismatch"]
    assert all(d["pages"] for d in body["documents"])
    assert "김합성" not in res.text and "박합성" not in res.text
    assert body["newIntake"]["allowed"] is True


async def test_deletion_request_closes_the_case_right_away(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0305: 요청 즉시 접근 차단. 같은 요청을 다시 보내면 같은 요청을 준다"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    first = await client.post(
        f"{V2}/{case}/deletion-request", json={"reasonCode": "WRONG_UPLOAD"}, headers=h
    )
    assert first.status_code == 201, first.text
    again = await client.post(
        f"{V2}/{case}/deletion-request", json={"reasonCode": "WRONG_UPLOAD"}, headers=h
    )
    assert again.status_code == 200
    assert (await client.get(f"{CASES}/{case}/removal", headers=h)).status_code == 404
    assert (await client.get(f"{V2}/{case}/identity", headers=h)).status_code == 410


async def test_reintake_makes_a_new_case_and_keeps_the_old_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """재접수는 새 접수 건과 새 환자 확인. 기존 건은 삭제 요청 전까지 그대로"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    old = await upload(client, h)
    await read(mixed())
    res = await client.post(
        V2,
        json={
            "uploads": [{"uploadKey": "k0"}],
            "replaces": old,
            "replaceReason": "PATIENT_MISMATCH",
        },
        headers={**h, "Idempotency-Key": "re-1"},
    )
    assert res.status_code == 201, res.text
    new = res.json()["caseId"]
    assert new != old
    assert (await client.get(f"{CASES}/{old}/removal", headers=h)).status_code == 200


async def test_others_cannot_request_deletion(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """요청 권한 없음(담당 아님): 화면 자료 404, 직접 요청도 막는다"""
    await person(db_session, "doc01", "김의료")
    await person(db_session, "doc02", "이의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    other = await signed_in(client, "doc02")
    assert (
        await client.get(f"{CASES}/{case}/removal", headers=other)
    ).status_code == 404
    res = await client.post(
        f"{V2}/{case}/deletion-request",
        json={"reasonCode": "WRONG_UPLOAD"},
        headers=other,
    )
    assert res.status_code in (403, 404), res.text


# ------------------------------------------------ 묶음 3 PO 회신(12-14) 반영


def refused() -> Exception:
    request = httpx.Request("POST", "https://engine.test/v2/responses")
    return httpx.HTTPStatusError(
        "engine", request=request, response=httpx.Response(400, request=request)
    )


async def test_all_failed_case_waits_for_reintake_and_points_to_failures(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Q-C25: 모든 파일 처리 실패는 '재접수 필요', 보조 문구 '문서를 처리하지 못함',
    사유 보기는 04.11. 03.02b 는 같은 보조 문구 표시만(링크 없음)"""
    doc = await person(db_session, "doc01", "김의료")
    await person(db_session, "int01", "정접수", role="intake", position=None)
    h = await signed_in(client, "int01")
    case = await staff_intake(client, h, doc.subject, "x")
    await read([refused(), refused()])
    staff_rows = (await client.get(f"{INTAKE}/cases", headers=h)).json()["items"]
    assert [(i["status"], i["failed"]) for i in staff_rows] == [("blocked", True)]
    mine = await signed_in(client, "doc01")
    body = (await client.get(CASES, headers=mine)).json()
    row = body["items"][0]
    assert row["caseRef"] == case and row["status"] == "NEEDS_REINTAKE"
    assert row["meta"] == [{"code": "processing_failed"}]
    assert row["action"]["op"] == "failures"
    assert body["counts"]["reintake"] == 1


async def test_staff_may_request_deletion_of_own_intake_before_confirmation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Q-C42 · 03.02b ⑥: 병원 설정과 관계없이 자기 접수 건이면 확인 전까지 삭제 요청"""
    doc = await person(db_session, "doc01", "김의료")
    await person(db_session, "int01", "정접수", role="intake", position=None)
    await person(db_session, "int02", "최접수", role="intake", position=None)
    h = await signed_in(client, "int01")
    case = await staff_intake(client, h, doc.subject, "d")
    done = await staff_intake(client, h, doc.subject, "c")
    await read(two_records() + two_records())
    rows = {
        i["caseRef"]: i
        for i in (await client.get(f"{INTAKE}/cases", headers=h)).json()["items"]
    }
    assert rows[case]["menu"]["deleteRequest"] is True
    removal = (await client.get(f"{CASES}/{case}/removal", headers=h)).json()
    assert removal["canDelete"] is True and removal["staff"] is True

    other = await signed_in(client, "int02")
    denied = await client.post(
        f"{INTAKE}/cases/{case}/deletion-request",
        json={"reasonCode": "WRONG_UPLOAD"},
        headers=other,
    )
    assert denied.status_code == 404, denied.text

    doc_h = await signed_in(client, "doc01")
    await confirm(client, doc_h, done)
    h = await signed_in(client, "int01")
    first = await client.post(
        f"{INTAKE}/cases/{case}/deletion-request",
        json={"reasonCode": "WRONG_UPLOAD"},
        headers=h,
    )
    assert first.status_code == 201, first.text
    again = await client.post(
        f"{INTAKE}/cases/{case}/deletion-request",
        json={"reasonCode": "WRONG_UPLOAD"},
        headers=h,
    )
    assert again.status_code == 200
    row = (
        await db_session.scalars(
            select(CaseDeletionRequest).where(
                CaseDeletionRequest.case_id == (await case_row(db_session, case)).id
            )
        )
    ).one()
    assert row.request_source == "STAFF_DIRECT"
    after = await client.post(
        f"{INTAKE}/cases/{done}/deletion-request",
        json={"reasonCode": "WRONG_UPLOAD"},
        headers=h,
    )
    assert after.status_code == 403
    assert after.json()["error"]["code"] == "RECEIPT_ALREADY_CONFIRMED"
    rows = {
        i["caseRef"]: i
        for i in (await client.get(f"{INTAKE}/cases", headers=h)).json()["items"]
    }
    assert rows[done]["menu"]["deleteRequest"] is False


async def test_reintake_with_delete_marks_the_request_as_scheduled(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Q-C39: 재접수 때 '삭제도 요청'은 새 건 환자 확인 뒤 출처
    REINTAKE_SCHEDULE(ADM 03.08 ⑩ '재접수에서 삭제 예약')로 남는다"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    old = await upload(client, h)
    await read(mixed())
    res = await client.post(
        V2,
        json={
            "uploads": [{"uploadKey": "k0"}],
            "replaces": old,
            "replaceReason": "PATIENT_MISMATCH",
            "deleteReplaced": True,
        },
        headers={**h, "Idempotency-Key": "re-del"},
    )
    assert res.status_code == 201, res.text
    new = res.json()["caseId"]
    put = await client.put(
        f"{V2}/{new}/uploads/k0",
        files=[("files", (FILENAME, _pdf("re-del"), "application/pdf"))],
        headers=h,
    )
    assert put.status_code == 201, put.text
    await read([record()])
    await confirm(client, h, new)
    row = (
        await db_session.scalars(
            select(CaseDeletionRequest).where(
                CaseDeletionRequest.case_id == (await case_row(db_session, old)).id
            )
        )
    ).one()
    assert row.request_source == "REINTAKE_SCHEDULE"
    assert row.reason_code == "WRONG_PATIENT"
