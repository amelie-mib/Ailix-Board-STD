"""ADM 01.01 운영 현황 (TEST-ADM-OV-01 ~ 04)

합성 계정, 합성 접수 건, 합성 오류 코드만 쓴다. 응답에 환자 이름과 파일명이 없는지,
값을 받지 못한 타일이 0 이나 정상으로 나오지 않는지, 준비 현황이 04.01 '오늘 진료'와
의료진 03.01 배너와 같은 수인지, 복사한 문의번호로 같은 04.05 기록을 찾는지 본다.
"""

import shutil
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.case_assignments import AssignmentRequest
from app.models.mediup import ReadingStatus
from app.routers import error_reports
from app.services import solution_status
from app.services.console import jobs as store
from app.services.console import overview, reassign
from app.services.mediup import assignment_change, status
from app.services.mediup import readiness as prepared
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    ORG,
    clinical_login,
    login,
    make,
    setting,
)
from tests.console.test_jobs import (
    FILE_NAME,
    PATIENT_NAME,
    audit,
    listing,
    new_case,
    read_as,
    row_of,
    team,
)
from tests.console.test_retention import request_delete, sealed

REPORT = HOST + "/api/v1/error-reports"
CLINICIAN_CASES = HOST + "/api/v1/clinician/cases"
AUTO_INTAKE = {
    "profiles": {"direct": True, "scan": True, "export": False, "bulk": False},
    "sources": [
        {
            "sourceRef": "SRC-01",
            "name": "스캔 받는 곳",
            "path": "/synthetic/scan",
            "profile": "scan",
            "deptRefs": ["진료협력센터"],
        }
    ],
    "keepDays": 3,
}


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    error_reports.limiter.reset()


async def home(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(API + "/overview", headers=BROWSER)
    assert response.status_code == 200, response.text
    assert PATIENT_NAME not in response.text and FILE_NAME not in response.text
    body: dict[str, Any] = response.json()
    return body


def tile_of(body: dict[str, Any], key: str) -> dict[str, Any]:
    return next(t for t in body["tiles"] if t["key"] == key)


async def test_values_not_received_are_never_zero_or_normal(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-OV-01: 값을 받지 못하면 정상이나 0으로 표시하지 않음"""
    await setting(db_session, "intake", AUTO_INTAKE)
    people = await team(db_session)
    await new_case(
        db_session, people["kim"], 1, readings=(ReadingStatus.DONE,), visit=0
    )
    monkeypatch.setattr(solution_status, "recent_engine_probe", lambda: None)
    monkeypatch.setattr(solution_status, "worker_state", lambda: (True, None))

    def no_disk(path: Any) -> Any:
        raise OSError("synthetic")

    monkeypatch.setattr(shutil, "disk_usage", no_disk)

    async def broken(db: Any, case: Any) -> Any:
        raise RuntimeError("synthetic")

    async def no_jobs(db: Any, tenant: Any) -> Any:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(overview, "classify", broken)
    monkeypatch.setattr(store, "unfinished", no_jobs)
    assert (await login(client, "ops01")).status_code == 200
    body = await home(client)
    # ② 판정하지 못한 건이 있으면 배너 수를 그리지 않는다
    assert body["autoIntake"] is True and body["readiness"] is None
    for key in ("jobs", "service", "storage"):
        tile = tile_of(body, key)
        assert tile["status"] == "UNKNOWN", key
        assert tile["status"] != "OK"
    jobs = tile_of(body, "jobs")
    assert "waiting" not in jobs and "failed" not in jobs
    assert "usedPercent" not in tile_of(body, "storage")
    assert {i["status"] for i in tile_of(body, "service")["items"]} == {"UNKNOWN"}


async def test_readiness_matches_jobs_today_and_clinician_banner(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-OV-02: 배너 = 04.01 '오늘 진료' = 같은 시점 의료진 03.01 배너 합계"""
    await setting(db_session, "intake", AUTO_INTAKE)
    people = await team(db_session)
    kim = people["kim"]
    done, queued, bad = ReadingStatus.DONE, ReadingStatus.QUEUED, ReadingStatus.FAILED
    await new_case(db_session, kim, 1, readings=(done,), visit=0)
    await new_case(db_session, kim, 2, readings=(queued,), visit=0)
    await new_case(db_session, kim, 3, readings=(bad,), visit=0)
    await new_case(db_session, kim, 4, visit=0)
    await new_case(db_session, kim, 5, readings=(done,), visit=1)

    headers = await clinical_login(client, "10231")
    clinician = await client.get(CLINICIAN_CASES, headers=headers)
    assert clinician.status_code == 200, clinician.text
    banner = clinician.json()["today"]

    assert (await login(client, "ops01")).status_code == 200
    body = await home(client)
    ready = body["readiness"]
    jobs_today = (await listing(client, chip="TODAY"))["counts"]["today"]
    assert ready["total"] == jobs_today == banner["total"] == 4
    # 같은 판정: 요약 준비 = 요약 완료 + 환자 확인 필요,
    # 의료진 '재접수 필요' = 처리 실패 + 재접수 필요
    assert ready["ready"] == banner["ready"] + banner["needCheck"]
    assert ready["processing"] == banner["processing"]
    assert ready["failed"] + ready["reintake"] == banner["reintake"]
    assert ready["failed"] >= 1 and ready["unassigned"] == 0
    assert ready["total"] == await store.today_visit_count(db_session, ORG)

    # 담당 미지정 건은 병원 전체 수에 들고 둘째 줄에만 따로 센다
    loose = await new_case(db_session, kim, 6, readings=(queued,), visit=0)
    loose.clinician_ref = assignment_change.released(ORG)
    await db_session.commit()
    body = await home(client)
    jobs_today = (await listing(client, chip="TODAY"))["counts"]["today"]
    assert body["readiness"]["total"] == jobs_today == 5
    assert body["readiness"]["unassigned"] == 1
    [unassigned] = [t for t in body["todos"] if t["type"] == "UNASSIGNED"]
    assert unassigned["count"] == 1
    assert unassigned["targetQuery"] == "/console/jobs?chip=UNASSIGNED"


async def test_unreadable_cases_stay_in_the_total_but_are_not_ready(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """H-10: 요약할 내용을 읽지 못한 건(모든 포함 문서가 CONTENT_EMPTY)은 전체 수에는
    들고 요약 준비에서는 빠진다. 판정은 01.03 · 의료진 03.01 과 같은 함수"""
    await setting(db_session, "intake", AUTO_INTAKE)
    people = await team(db_session)
    kim = people["kim"]
    done = ReadingStatus.DONE
    empty = await new_case(db_session, kim, 1, readings=(done, done), visit=0)
    full = await new_case(db_session, kim, 2, readings=(done,), visit=0)
    await read_as(db_session, full, ["FULL"])
    half = await new_case(db_session, kim, 3, readings=(done, done), visit=0)
    await read_as(db_session, empty, ["CONTENT_EMPTY", "CONTENT_EMPTY"])
    await read_as(db_session, half, ["CONTENT_EMPTY", "FULL"])
    assert (await login(client, "ops01")).status_code == 200
    ready = (await home(client))["readiness"]
    # 나머지 두 건은 요약을 만들기 전이라 처리 중이다
    assert (ready["total"], ready["unreadable"]) == (3, 1)
    assert ready["ready"] + ready["processing"] == 2
    snap = await status.snapshot(db_session, empty)
    assert all(m.included for m in snap.members)
    assert prepared.unreadable(snap) is True
    assert prepared.unreadable(await status.snapshot(db_session, half)) is False
    assert await prepared.unreadable_cases(db_session, [empty.id, half.id]) == {
        empty.id
    }


async def test_banner_tiles_and_badges_carry_no_links(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-OV-03: 배너, 타일, 배지에는 이동이 없고 링크(확인 항목)만 이동한다.

    API 에는 배너 · 타일에 이동 값이 없다. 화면 쪽 누름 반응은 로컬 서버에서 직접 확인.
    """
    await setting(db_session, "intake", AUTO_INTAKE)
    people = await team(db_session)
    await new_case(
        db_session, people["kim"], 1, readings=(ReadingStatus.FAILED,), visit=0
    )
    assert (await login(client, "ops01")).status_code == 200
    body = await home(client)
    assert set(body["readiness"]) == {
        "total",
        "ready",
        "processing",
        "failed",
        "reintake",
        "unreadable",
        "unassigned",
        "observedAt",
    }
    for tile in body["tiles"]:
        assert not any("href" in k.lower() or "target" in k.lower() for k in tile)
    [failed] = [t for t in body["todos"] if t["type"] == "FAILED"]
    assert failed["count"] == 1 and failed["targetScreen"] == "04.02"
    assert failed["targetQuery"].startswith("/console/jobs/JOB-")


async def test_copied_inquiry_number_finds_the_same_error_record(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-OV-04: 의료진 04.12 에서 복사한 문의번호로 찾으면 04.05 의 같은 기록"""
    people = await team(db_session)
    await new_case(db_session, people["kim"], 7, readings=(ReadingStatus.FAILED,))
    assert (await login(client, "ops01")).status_code == 200
    job_ref = row_of(await listing(client), 7)["jobRef"]
    headers = await clinical_login(client, "10231")
    reported = await client.post(
        REPORT,
        json={
            "screenId": "04.12",
            "code": "SOURCE_LINK_MISSING",
            "requestId": str(uuid4()),
            "jobRef": job_ref,
        },
        headers=headers,
    )
    assert reported.status_code == 201, reported.text
    ref = reported.json()["errorRef"]

    assert (await login(client, "ops01")).status_code == 200
    # 소문자와 앞뒤 공백도 같은 번호
    found = await client.get(
        API + "/overview/lookup", params={"ref": f"  {ref.lower()} "}, headers=BROWSER
    )
    assert found.status_code == 200, found.text
    hit = found.json()
    assert set(hit) == {"kind", "at", "targetScreen", "targetRef", "targetQuery"}
    assert (hit["kind"], hit["targetScreen"], hit["targetRef"]) == (
        "ERROR",
        "04.05",
        ref,
    )
    assert hit["targetQuery"] == f"/console/errors?ref={ref}"
    same = await client.get(API + "/errors", params={"ref": ref}, headers=BROWSER)
    assert same.json()["matchedRef"] == ref

    # 작업 번호와 문서 접수번호도 같은 칸에서 찾는다
    job = (
        await client.get(
            API + "/overview/lookup", params={"ref": job_ref}, headers=BROWSER
        )
    ).json()
    assert (job["kind"], job["targetQuery"]) == ("JOB", f"/console/jobs/{job_ref}")
    intake = (
        await client.get(
            API + "/overview/lookup", params={"ref": "007"}, headers=BROWSER
        )
    ).json()
    assert (intake["kind"], intake["targetScreen"]) == ("INTAKE", "06.01")
    assert PATIENT_NAME not in str(intake) and FILE_NAME not in str(intake)
    missing = await client.get(
        API + "/overview/lookup", params={"ref": "ERR-00000000"}, headers=BROWSER
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["message"] == (
        "이 번호로 찾은 기록이 없습니다. 번호를 다시 확인해 주세요."
    )
    # 감사에는 번호 종류와 결과 종류만. 번호 원문은 없다
    events = await audit(db_session, "INQUIRY_SEARCHED")
    assert [(e["refKind"], e["resultKind"]) for e in events] == [
        ("ERROR", "ERROR"),
        ("JOB", "JOB"),
        ("INTAKE", "INTAKE"),
        ("ERROR", None),
    ]
    assert all(ref not in str(e) and job_ref not in str(e) for e in events)


async def test_todos_follow_the_signed_in_role(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑦ 로그인한 역할이 처리하는 유형만. 계정관리자는 담당 변경 요청과 재지정 대기"""
    people = await team(db_session)
    kim = people["kim"]
    await new_case(db_session, kim, 1, readings=(ReadingStatus.FAILED,), visit=0)
    asked = await new_case(db_session, kim, 2, readings=(ReadingStatus.DONE,), visit=0)

    db_session.add(
        AssignmentRequest(
            id=str(uuid4()),
            tenant=ORG,
            case_id=asked.id,
            requester_ref=f"person:{ORG}:{kim.subject}",
            reason="NOT_MY_PATIENT",
            memo=None,
            requested_ref=None,
            state=reassign.OPEN,
            reject_reason=None,
            request_id=str(uuid4()),
            created_at=datetime.now(UTC),
            decided_at=None,
        )
    )
    await db_session.commit()
    assert (await login(client, "ops01")).status_code == 200
    ops = await home(client)
    assert {t["type"] for t in ops["todos"]} == {"FAILED"}
    assert ops["deletions"] is None

    assert (await login(client, "acct01")).status_code == 200
    acct = await home(client)
    kinds = {t["type"]: t for t in acct["todos"]}
    assert set(kinds) == {"ASSIGN_REQUEST"}
    assert (kinds["ASSIGN_REQUEST"]["count"], kinds["ASSIGN_REQUEST"]["today"]) == (
        1,
        1,
    )
    assert kinds["ASSIGN_REQUEST"]["targetQuery"] == "/console/reassign?type=REQUEST"

    await make(
        db_session, "sec01", "한보안", ops=["security_officer"], dept="의료정보팀"
    )
    assert (await login(client, "sec01")).status_code == 200
    sec = await home(client)
    assert sec["todos"] == [] and sec["deletions"] == []
    roles_seen = [e["roles"] for e in await audit(db_session, "OPS_HOME_VIEWED")]
    assert roles_seen == [["operator"], ["account_manager"], ["security_officer"]]


async def test_storage_tile_reads_usage_and_warning_threshold(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """⑥ 사용률과 경고 기준(05.04 ⑤). 병원이 경고 기준을 정하지 않았으면 제품이 임의
    수치로 칠하지 않고 '경고 기준 없음'(중립), 보조 문구는 접수 제한 기준. 접수 제한
    기준(05.04 ⑬ 95%) 이상이면 경고 기준과 관계없이 '위험'(Q-197)"""
    from types import SimpleNamespace

    await team(db_session)
    used = {"gb": 85}

    def disk(path: object) -> SimpleNamespace:
        gb = 1024**3
        return SimpleNamespace(
            total=100 * gb, used=used["gb"] * gb, free=(100 - used["gb"]) * gb
        )

    monkeypatch.setattr(shutil, "disk_usage", disk)
    assert (await login(client, "admin01")).status_code == 200
    tile = tile_of(await home(client), "storage")
    assert (
        tile["usedPercent"],
        tile["warnPercent"],
        tile["limitPercent"],
        tile["status"],
    ) == (85, None, 95, "NO_THRESHOLD")
    used["gb"] = 95
    assert tile_of(await home(client), "storage")["status"] == "CRITICAL"

    # 병원이 경고 기준을 정하면 그 값으로 칠한다
    used["gb"] = 85
    assert overview.storage_tile(80)["status"] == "WARNING"
    assert overview.storage_tile(90)["status"] == "OK"
    used["gb"] = 96
    assert overview.storage_tile(90)["status"] == "CRITICAL"


async def test_service_tile_mixes_engine_and_folder_check_times(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """⑤ 엔진 확인 시각(시간대 있음)과 받는 곳 확인 시각(SQLite 는 시간대 없음)을
    함께 견준다"""
    from types import SimpleNamespace

    from app.services.console import intake

    await setting(db_session, "intake", AUTO_INTAKE)
    await team(db_session)
    engine_at = datetime.now(UTC)
    folder_at = engine_at.replace(tzinfo=None) - timedelta(minutes=3)
    probe = SimpleNamespace(result="ok", checked_at=engine_at)
    monkeypatch.setattr(solution_status, "recent_engine_probe", lambda: probe)
    monkeypatch.setattr(solution_status, "worker_state", lambda: (True, 1.0))

    async def statuses(db: Any, tenant: str) -> dict[str, Any]:
        return {"SRC-01": SimpleNamespace(status=intake.OK, checked_at=folder_at)}

    monkeypatch.setattr(intake, "statuses", statuses)
    assert (await login(client, "ops01")).status_code == 200
    tile = tile_of(await home(client), "service")
    assert tile["status"] == "OK"
    assert {i["service"]: i["status"] for i in tile["items"]}["INTAKE_FOLDER"] == "OK"
    # 두 시각 중 이른 것(받는 곳 확인)
    seen = datetime.fromisoformat(tile["observedAt"].replace("Z", "+00:00"))
    assert abs(seen - folder_at.replace(tzinfo=UTC)) < timedelta(seconds=1)


async def test_deletion_rows_with_open_tracks(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑦-1 열린 삭제 요청이 있을 때도 운영 현황이 열린다(접수 번호를 붙여 보여 준다)"""
    owner = await make(db_session, "10231", "김의료", role="clinician", dept="내과")
    await make(db_session, "sec01", "백보안", ops=["security_officer"])
    case = await sealed(db_session, owner, 7, days=30)
    await request_delete(db_session, case, owner)
    assert (await login(client, "sec01")).status_code == 200
    body = await home(client)
    assert body["deletions"], body["deletions"]
    # 보존 기간이 없어 미룬 요청(묶음) 한 줄로 보인다
    assert [row["type"] for row in body["deletions"]] == ["RETENTION_UNSET"]
