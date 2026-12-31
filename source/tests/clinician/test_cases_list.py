"""03.01 담당 환자 문서(묶음 3) 서버 시험

수용 기준: TEST-A26-0301(범위), TEST-A26-0301a(첫 이용 0건),
TEST-UX-0301b(검색 결과 없음).
계정, 문서, 엔진 응답은 모두 합성이다.
"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import AccountSupervisor
from app.models.mediup import Case
from app.services import clock
from tests.clinician.cases_helpers import (
    CASES,
    V2,
    case_row,
    confirm,
    listed,
    person,
    read,
    signed_in,
    supervise,
    two_records,
    upload,
)
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    BROWSER,
    HOST,
    console_env,
)


async def test_first_use_has_no_rows_and_every_count_is_zero(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0301a: 첫 이용 0건은 오류가 아니라 빈 목록"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    body = await listed(client, h)
    assert body["items"] == []
    assert set(body["counts"].values()) == {0}
    assert body["today"]["total"] == 0
    assert body["deletedByOthers"] == 0
    assert body["nextOffset"] is None
    assert body["newIntake"] == {"allowed": True, "reason": None}


async def test_list_holds_only_my_cases_and_rows_follow_the_status_rules(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0301: 내가 접수했거나 담당인 건만.
    확인 전에는 환자 이름을 싣지 않는다"""
    await person(db_session, "doc01", "김의료")
    await person(db_session, "doc02", "박의료")
    # 한 브라우저(쿠키 하나)라 사용자를 바꿀 때마다 다시 로그인한다
    other_h = await signed_in(client, "doc02")
    other = await upload(client, other_h)
    mine_h = await signed_in(client, "doc01")
    mine = await upload(client, mine_h)

    body = await listed(client, mine_h)
    assert [i["caseRef"] for i in body["items"]] == [mine]
    row = body["items"][0]
    assert row["status"] == "PROCESSING"
    assert row["meta"][0]["code"] == "finding_patient"
    # Q-C24: 넷 중 둘째 단계(1 접수 완료, 2 환자 정보 찾기, 3 요약 만들기, 4 환자 확인)
    assert row["meta"][0]["step"] == 2 and row["meta"][0]["totalSteps"] == 4
    assert row["action"] == {
        "kind": "link",
        "label": "view_progress",
        "op": "progress",
    }
    assert row["patient"] is None and row["route"]["kind"] == "SELF"
    assert row["documents"]["count"] == 2

    await read(two_records() + two_records())
    row = (await listed(client, mine_h))["items"][0]
    assert row["status"] == "NEEDS_PATIENT_CHECK"
    assert row["patient"] is None
    assert row["readPatient"]["name"] == "김합성"
    assert row["action"]["op"] == "identity"
    assert row["menu"] == {
        "reintake": True,
        "deleteRequest": True,
        "assigneeChange": True,
        "assigneeRequired": True,
    }

    await confirm(client, mine_h, mine)
    row = (await listed(client, mine_h))["items"][0]
    assert row["status"] in ("SUMMARY_READY", "PROCESSING")
    assert row["patient"]["name"] == "김합성"

    # 범위 밖 접수 건 직접 주소는 404(02.05)
    res = await client.get(f"{V2}/{other}", headers=mine_h)
    assert res.status_code == 404


async def test_resident_sees_the_supervising_professor_cases_until_the_end_date(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-A26-0301 · ⑯: 전공의는 담당 교수 지정 범위를 함께 본다.
    지정이 끝나면 빠진다"""
    professor = await person(db_session, "doc01", "김의료")
    resident = await person(db_session, "res01", "김전공", position="RESIDENT")
    await person(db_session, "doc02", "박의료")
    prof_h = await signed_in(client, "doc01")
    case = await upload(client, prof_h)
    other_h = await signed_in(client, "doc02")
    await upload(client, other_h)

    res_h = await signed_in(client, "res01")
    assert (await listed(client, res_h))["items"] == []
    await supervise(db_session, resident, professor)
    body = await listed(client, res_h)
    assert [i["caseRef"] for i in body["items"]] == [case]
    assert body["items"][0]["owner"] == "김의료"
    assert body["professors"] == [
        {
            "ref": professor.subject,
            "name": "김의료",
            "endsOn": body["professors"][0]["endsOn"],
        }
    ]
    picked = await listed(client, res_h, professor=professor.subject)
    assert [i["caseRef"] for i in picked["items"]] == [case]
    bad = await client.get(CASES, params={"professor": "u_unknown"}, headers=res_h)
    assert bad.status_code == 422
    # 한 건 조회(v2.0 경로)도 같은 범위
    assert (await client.get(f"{V2}/{case}", headers=res_h)).status_code == 200

    await db_session.execute(
        update(AccountSupervisor).values(ends_on=clock.today() - timedelta(days=1))
    )
    await db_session.commit()
    assert (await listed(client, res_h))["items"] == []
    assert (await client.get(f"{V2}/{case}", headers=res_h)).status_code == 404


async def test_resident_has_no_delete_request_on_the_professor_case(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.05 · 12-15 PO: [삭제 요청]은 접수한 계정과 담당 의료진만. 담당 교수 범위로만
    보는 전공의에게는 줄 메뉴 · 03.05 화면 모두 숨긴다(재접수 메뉴도 없음)"""
    professor = await person(db_session, "doc01", "김의료")
    resident = await person(db_session, "res01", "김전공", position="RESIDENT")
    prof_h = await signed_in(client, "doc01")
    case = await upload(client, prof_h)
    await read(two_records())
    await supervise(db_session, resident, professor)

    res_h = await signed_in(client, "res01")
    row = (await listed(client, res_h))["items"][0]
    assert row["caseRef"] == case
    assert row["menu"] == {
        "reintake": False,
        "deleteRequest": False,
        "assigneeChange": False,
    }
    removal = await client.get(f"{CASES}/{case}/removal", headers=res_h)
    assert removal.status_code == 200, removal.text
    assert removal.json()["canDelete"] is False
    assert removal.json()["alsoDelete"] is False
    assert removal.json()["staff"] is False

    prof_h = await signed_in(client, "doc01")
    mine = (await listed(client, prof_h))["items"][0]
    assert mine["menu"]["deleteRequest"] is True


async def test_search_by_number_and_confirmed_name_and_no_query_in_audit(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """② 검색 · TEST-UX-0301b: 이름은 확인을 마친 건만, 검색어 원문은 감사에 없다"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    number = f"{(await case_row(db_session, case)).display_no:03d}"

    assert len((await listed(client, h, q=number))["items"]) == 1
    assert (await listed(client, h, q="김합성"))["items"] == []
    await confirm(client, h, case)
    assert len((await listed(client, h, q="김합성"))["items"]) == 1
    empty = await listed(client, h, q="없는환자")
    assert empty["items"] == []
    assert empty["counts"]["all"] == 0
    for row in await db_session.scalars(select(AuditEvent)):
        assert "없는환자" not in str(row.detail)
        assert "김합성" not in str(row.detail)
    logged = [
        r.detail
        for r in await db_session.scalars(select(AuditEvent))
        if r.detail and r.detail.get("event") == "EVT-CLN-03.01"
    ]
    assert logged and logged[-1]["searched"] is True


async def test_my_deletion_request_moves_the_row_to_the_deleted_filter(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑦: 삭제 요청 건은 기본 목록에서 빠지고 필터에만. 7일 안에는 [삭제 요청 취소]"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    res = await client.post(
        f"{V2}/{case}/deletion-request", json={"reasonCode": "WRONG_UPLOAD"}, headers=h
    )
    assert res.status_code in (200, 201), res.text

    body = await listed(client, h)
    assert body["items"] == [] and body["counts"]["deleted"] == 1
    deleted = (await listed(client, h, status="deleted"))["items"][0]
    assert deleted["status"] == "DELETE_REQUESTED"
    assert deleted["deletion"]["requestedByMe"] is True
    assert deleted["action"]["op"] == "cancel_delete"
    assert body["deletedByOthers"] == 0


async def test_visit_and_deleted_filters_ignore_the_received_period(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """②: '오늘 진료' · '삭제 요청 건'은 접수일 기간과 관계없다"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    today = clock.today()
    visit, removed, plain = [await upload(client, h) for _ in range(3)]
    old = datetime.now(UTC) - timedelta(days=40)
    await db_session.execute(
        update(Case)
        .where(Case.public_id.in_([visit, removed, plain]))
        .values(created_at=old)
    )
    await db_session.execute(
        update(Case).where(Case.public_id == visit).values(visit_date=today)
    )
    await db_session.commit()
    res = await client.post(
        f"{V2}/{removed}/deletion-request",
        json={"reasonCode": "WRONG_UPLOAD"},
        headers=h,
    )
    assert res.status_code in (200, 201), res.text

    since = (today - timedelta(days=29)).isoformat()
    body = await listed(client, h, dateFrom=since)
    assert body["items"] == [] and body["counts"]["all"] == 0
    assert body["counts"]["today"] == 1 and body["today"]["total"] == 1
    assert body["counts"]["deleted"] == 1
    rows = (await listed(client, h, dateFrom=since, status="today"))["items"]
    assert [r["caseRef"] for r in rows] == [visit]
    rows = (await listed(client, h, dateFrom=since, status="deleted"))["items"]
    assert [r["caseRef"] for r in rows] == [removed]


async def test_intake_pending_and_signed_out_accounts_get_no_list(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """문서접수 계정은 403(03.02b), 세션이 없으면 401, 변경 대기는 403"""
    await person(db_session, "int01", "이접수", role="intake", position=None)
    h = await signed_in(client, "int01")
    assert (await client.get(CASES, headers=h)).status_code == 403
    assert (await client.get(CASES, headers=BROWSER)).status_code in (401, 403)


async def test_deleted_notice_is_shown_to_the_requester(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """02.05 화면 B-1: 요청자 본인은 404 대신 안내(요청자 역할 · 일시만)"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    res = await client.post(
        f"{V2}/{case}/deletion-request", json={"reasonCode": "WRONG_UPLOAD"}, headers=h
    )
    assert res.status_code in (200, 201), res.text
    notice = await client.get(f"{HOST}/api/v1/deletion-notices/{case}", headers=h)
    assert notice.status_code == 200, notice.text
    body = notice.json()
    assert body["phase"] == "deleted" and body["canCancel"] is True
    assert "김합성" not in notice.text


async def test_deleted_filter_row_names_only_confirmed_cases(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑦ 화면 B: 확인을 마친 건은 '삭제 요청 건' 줄에도 이름, 확인 전 건은 이름 없음"""
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h)
    await read(two_records())
    await confirm(client, h, case)
    other = await upload(client, h)
    await read(two_records())
    for ref in (case, other):
        res = await client.post(
            f"{V2}/{ref}/deletion-request",
            json={"reasonCode": "WRONG_UPLOAD"},
            headers=h,
        )
        assert res.status_code in (200, 201), res.text
    items = (await listed(client, h, status="deleted"))["items"]
    by_ref = {i["caseRef"]: i for i in items}
    assert by_ref[case]["patient"]["name"] == "김합성"
    assert by_ref[other]["patient"] is None
