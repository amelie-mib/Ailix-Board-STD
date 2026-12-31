"""2인 승인의 승인 요청(ADM 02.04, 12-21 PO): 요청 · 승인 · 반려 · 취소 · 만료 · 무효

계정, 접수, 백업은 모두 합성 값이다.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import AppException
from app.models.console import ApprovalRequest, BackupRun
from app.models.mediup import Case, CaseState
from app.services import clock
from app.services.console import approval_requests, audit_trail, deletions
from app.services.console import retention as ret
from tests.console.conftest import API, BROWSER, HOST, ORG, PW, login, make
from tests.console.system_helpers import (
    admin,
    backup_argv,
    report_backup,
    schema_at,
)
from tests.console.test_policy import apply_body, audit, save, validate, view
from tests.console.test_retention import (
    all_classes,
    request_delete,
    sealed,
    set_policy,
    state_of,
    track_for,
)

APPLY = API + "/settings/apply"
APPROVALS = API + "/approvals"
DEL = API + "/deletions/DEL-001"


@pytest.fixture(autouse=True)
def install(tmp_path: Path) -> Iterator[None]:
    settings.mediup_deletion_ledger = str(tmp_path / "ledger.jsonl")
    settings.mediup_two_person_approval = True
    yield
    settings.mediup_two_person_approval = False


async def managers(db: AsyncSession, count: int = 3) -> None:
    for no in range(1, count + 1):
        row = await make(db, f"pol0{no}", f"정책{no}", ops=["policy_manager"])
        row.extra_permissions = ["delete_run"]
    await make(db, "ops01", "오운영", ops=["operator"])
    await db.commit()


async def act(client: AsyncClient, asked: str, action: str, **over: Any) -> Any:
    body: dict[str, Any] = {"requestId": str(uuid4())}
    if action == "approve":
        body["password"] = PW
    if action == "reject":
        body["reason"] = "근거 문서가 없음"
    return await client.post(
        f"{APPROVALS}/{asked}/{action}", headers=BROWSER, json={**body, **over}
    )


def code(res: Any) -> tuple[int, str]:
    return res.status_code, res.json()["error"]["code"]


async def ask_policy(client: AsyncClient, idle: int = 40) -> dict[str, Any]:
    """pol01 이 설정 적용의 승인을 요청한다"""
    assert (await login(client, "pol01")).status_code == 200
    await save(client, "/session", clinicianIdleMin=idle)
    checked = await validate(client)
    res = await client.post(APPLY, headers=BROWSER, json=apply_body(checked))
    assert res.status_code == 202, res.text
    asked: dict[str, Any] = res.json()["twoPerson"]["pending"]
    return asked


async def stages(db: AsyncSession) -> list[str]:
    return [e["stage"] for e in await audit(db, approval_requests.EVENT)]


async def todo(client: AsyncClient) -> list[tuple[str, int, str]]:
    found = (await client.get(API + "/overview", headers=BROWSER)).json()["todos"]
    return [
        (t["approvalKind"], t["count"], t["targetQuery"])
        for t in found
        if t["type"] == "APPROVAL"
    ]


# ---------------------------------------------------------------- 정책 적용


async def test_policy_is_applied_when_another_manager_approves(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    asked = await ask_policy(client)
    assert asked["mine"] is True and asked["reason"] == "병원 규정 반영"
    left = datetime.fromisoformat(asked["expiresAt"]) - datetime.now(UTC)
    assert timedelta(hours=23, minutes=55) < left <= timedelta(hours=24)
    # 본인에게는 01.01 에 보이지 않고, 본인은 승인도 반려도 못 한다
    assert await todo(client) == []
    for action in ("approve", "reject"):
        assert code(await act(client, asked["id"], action)) == (409, "SAME_APPROVER")
    assert (await view(client, "/apply"))["policyVersion"] is None

    assert (await login(client, "pol02")).status_code == 200
    assert await todo(client) == [("POLICY", 1, "/console/apply/confirm")]
    seen = (await view(client, "/apply"))["twoPerson"]
    assert seen["pending"]["name"] == "정책1" and seen["pending"]["mine"] is False
    assert seen["approverMissing"] is False
    wrong = await act(client, asked["id"], "approve", password="synthetic wrong 1.")
    assert code(wrong) == (422, "PASSWORD_MISMATCH")
    once = str(uuid4())
    done = await act(client, asked["id"], "approve", requestId=once)
    assert done.status_code == 200, done.text
    job = done.json()["jobId"]
    assert job and done.json()["approval"]["state"] == "APPROVED"
    applied = await view(client, "/session")
    assert applied["applied"]["clinicianIdleMin"] == 40
    # 응답을 잃은 같은 승인은 다시 적용하지 않고, 다른 승인은 막는다
    again = await act(client, asked["id"], "approve", requestId=once)
    assert again.status_code == 200 and again.json()["jobId"] == job
    assert code(await act(client, asked["id"], "approve")) == (409, "APPROVAL_CLOSED")
    [event] = await audit(db_session, "EVT-POL-APPLY")
    assert event["twoPerson"] is True and event["reason"] == "병원 규정 반영"
    assert event["approvedBy"] == event["executor"] != event["approvalRequestedBy"]
    assert await stages(db_session) == ["REQUESTED", "APPROVED"]
    assert PW not in str(await audit(db_session, approval_requests.EVENT))


async def test_only_one_request_waits_for_a_target(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """같은 대상의 대기 요청은 한 건. 화면과 DB 가 함께 막는다"""
    await managers(db_session)
    asked = await ask_policy(client)
    shown = await view(client, "/apply")
    second = await client.post(APPLY, headers=BROWSER, json=apply_body(shown))
    assert code(second) == (409, "APPROVAL_PENDING")
    row = await db_session.get(ApprovalRequest, asked["id"])
    assert row is not None
    copied = {
        c.name: getattr(row, c.name) for c in ApprovalRequest.__table__.columns
    } | {"id": str(uuid4()), "request_id": str(uuid4())}
    db_session.add(ApprovalRequest(**copied))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
    # 끝난 요청은 몇 건이든 남는다
    db_session.add(ApprovalRequest(**(copied | {"state": "REJECTED"})))
    await db_session.commit()


async def test_reject_needs_a_reason_and_tells_the_requester(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    asked = await ask_policy(client)
    assert (await login(client, "pol02")).status_code == 200
    assert (await act(client, asked["id"], "reject", reason="")).status_code == 422
    assert (await act(client, asked["id"], "reject")).status_code == 200
    assert await todo(client) == []
    assert (await view(client, "/apply"))["twoPerson"]["returned"] is None
    assert (await login(client, "pol01")).status_code == 200
    two = (await view(client, "/apply"))["twoPerson"]
    assert two["pending"] is None
    assert (two["returned"]["state"], two["returned"]["reason"]) == (
        "REJECTED",
        "근거 문서가 없음",
    )
    # 같은 설정 초안으로 다시 요청할 수 있다
    shown = await view(client, "/apply")
    res = await client.post(APPLY, headers=BROWSER, json=apply_body(shown))
    assert res.status_code == 202, res.text
    assert await audit(db_session, "EVT-POL-APPLY") == []


async def test_only_the_requester_cancels(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    asked = await ask_policy(client)
    assert (await login(client, "ops01")).status_code == 200
    for action in ("approve", "reject", "cancel"):
        assert (await act(client, asked["id"], action)).status_code == 403
    assert (await login(client, "pol02")).status_code == 200
    assert code(await act(client, asked["id"], "cancel")) == (403, "APPROVAL_NOT_MINE")
    assert (await login(client, "pol01")).status_code == 200
    assert (await act(client, asked["id"], "cancel")).status_code == 200
    assert code(await act(client, asked["id"], "cancel")) == (409, "APPROVAL_CLOSED")
    assert (await login(client, "pol02")).status_code == 200
    assert code(await act(client, asked["id"], "approve")) == (409, "APPROVAL_CLOSED")
    assert await stages(db_session) == ["REQUESTED", "CANCELLED"]


async def test_request_expires_after_a_day(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    asked = await ask_policy(client)
    await db_session.execute(
        update(ApprovalRequest).values(expires_at=clock.now() - timedelta(seconds=1))
    )
    await db_session.commit()
    assert (await login(client, "pol02")).status_code == 200
    assert await todo(client) == []
    late = await act(client, asked["id"], "approve")
    assert code(late) == (409, "APPROVAL_CLOSED")
    assert late.json()["error"]["details"]["state"] == "EXPIRED"
    assert await stages(db_session) == ["REQUESTED", "EXPIRED"]
    assert await audit(db_session, "EVT-POL-APPLY") == []
    assert (await login(client, "pol01")).status_code == 200
    two = (await view(client, "/apply"))["twoPerson"]
    assert two["returned"]["state"] == "EXPIRED"


async def test_a_changed_draft_makes_the_request_invalid(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    asked = await ask_policy(client)
    await save(client, "/session", clinicianIdleMin=45)
    assert (await login(client, "pol02")).status_code == 200
    assert await todo(client) == []
    late = await act(client, asked["id"], "approve")
    assert late.json()["error"]["details"]["state"] == "INVALID"
    assert await approval_requests.sweep(db_session, ORG) == 0
    assert await stages(db_session) == ["REQUESTED", "INVALID"]
    assert (await view(client, "/session"))["applied"]["clinicianIdleMin"] != 45


async def test_worker_marks_old_requests(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    await ask_policy(client)
    assert await approval_requests.sweep(db_session, "other-hospital") == 0
    assert await approval_requests.sweep(db_session, ORG) == 0
    await save(client, "/session", clinicianIdleMin=45)
    assert await approval_requests.sweep(db_session, ORG) == 1
    await db_session.commit()
    row = await db_session.scalar(select(ApprovalRequest))
    assert row is not None and row.state == "INVALID"
    assert "EVT-APPROVAL" in str(audit_trail.GROUPS)


async def test_two_approvals_at_once_run_once(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """두 사람이 같은 대기 상태를 읽고 함께 눌러도 뒤에 온 쪽은 0행이 바뀐다"""
    await managers(db_session)
    asked = await ask_policy(client)
    row = await approval_requests.by_id(db_session, ORG, asked["id"])

    class Person:
        ref, login, name, tenant = "operator:hospital:x", "x", "합성", ORG

    actor: Any = Person()
    await db_session.execute(
        update(ApprovalRequest)
        .values(state="APPROVED")
        .execution_options(synchronize_session=False)
    )
    await db_session.commit()
    assert row.state == "PENDING"  # 이 세션이 앞서 읽은 값
    with pytest.raises(AppException) as raised:
        await approval_requests.claim(db_session, row, "APPROVED", actor, str(uuid4()))
    assert raised.value.code == "APPROVAL_CLOSED"


async def test_failed_apply_leaves_the_request_waiting(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """승인과 적용이 한 트랜잭션이라 적용이 실패하면 승인도 되돌아간다"""
    from app.services.console import settings as hospital

    await managers(db_session)
    asked = await ask_policy(client)
    assert (await login(client, "pol02")).status_code == 200

    async def broken(*args: Any) -> Any:
        raise RuntimeError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(hospital, "apply_draft", broken)
        with pytest.raises(RuntimeError):
            await act(client, asked["id"], "approve")
    assert await stages(db_session) == ["REQUESTED"]
    assert (await act(client, asked["id"], "approve")).status_code == 200


async def test_requests_stay_inside_the_hospital(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await managers(db_session)
    asked = await ask_policy(client)
    await db_session.execute(update(ApprovalRequest).values(tenant="other-hospital"))
    await db_session.commit()
    assert (await login(client, "pol02")).status_code == 200
    assert (await act(client, asked["id"], "approve")).status_code == 404
    assert await todo(client) == []


# ---------------------------------------------------------------- 완전 삭제


async def ready_case(client: AsyncClient, db: AsyncSession) -> tuple[Case, int]:
    settings.mediup_two_person_approval = False
    await managers(db)
    kim = await make(db, "10231", "김의료", role="clinician", position="SPECIALIST")
    case = await sealed(db, kim, 6, 400)
    await request_delete(db, case, kim)
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db, all_classes(30, BACKUP={"duration": 30}), confirm=True)
    settings.mediup_two_person_approval = True
    assert await deletions.run(db, ORG) == 0
    return case, (await track_for(db, case)).version


async def ask_purge(client: AsyncClient, version: int) -> dict[str, Any]:
    res = await client.post(
        DEL + "/run",
        headers=BROWSER,
        json={
            "expectedVersion": version,
            "requestId": str(uuid4()),
            "reason": "보존 기간 지남",
            "password": PW,
        },
    )
    assert res.status_code == 202, res.text
    asked: dict[str, Any] = res.json()["approval"]
    return asked


async def test_purge_runs_when_approved(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    case, version = await ready_case(client, db_session)
    asked = await ask_purge(client, version)
    assert await deletions.run(db_session, ORG) == 0
    assert await state_of(db_session, case) == CaseState.SEALED
    # 삭제 실행 권한이 없는 정책관리자에게는 보이지 않고 승인도 못 한다
    plain = await make(db_session, "pol04", "정책4", ops=["policy_manager"])
    assert plain.extra_permissions in (None, [])
    assert (await login(client, "pol04")).status_code == 200
    assert await todo(client) == []
    assert code(await act(client, asked["id"], "approve")) == (
        403,
        "DELETE_RUN_REQUIRED",
    )
    assert (await login(client, "pol02")).status_code == 200
    assert await todo(client) == [("PURGE", 1, "/console/deletions/DEL-001")]
    done = await act(client, asked["id"], "approve")
    assert done.status_code == 200, done.text
    assert await state_of(db_session, case) == CaseState.PURGED
    [event] = await audit(db_session, "PURGE_EXECUTED")
    assert event["trigger"] == "MANUAL" and event["twoPerson"] is True
    assert event["approvedBy"] == event["executor"] != event["approvalRequestedBy"]
    assert code(await act(client, asked["id"], "approve")) == (409, "APPROVAL_CLOSED")


async def test_purge_request_is_invalid_after_a_hold(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """요청한 뒤 보존 잠금이 걸리면 대상이 바뀐 것이다"""
    case, version = await ready_case(client, db_session)
    asked = await ask_purge(client, version)
    await deletions.place_hold(db_session, ORG, case.id, "보존 필요", "seed")
    await db_session.commit()
    assert (await login(client, "pol02")).status_code == 200
    late = await act(client, asked["id"], "approve")
    assert late.json()["error"]["details"]["state"] == "INVALID"
    assert await state_of(db_session, case) == CaseState.SEALED
    assert (await track_for(db_session, case)).state == ret.HELD_LOCK


# ---------------------------------------------------------------- 복구

RESTORE = API + "/restore"
OPS = API + "/operations"


async def restore_site(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await schema_at(db)
    await managers(db)
    await report_backup(monkeypatch, *backup_argv())
    await report_backup(monkeypatch, *backup_argv())
    await admin(client, db, "restore")


async def ask_restore(client: AsyncClient) -> Any:
    return await client.post(
        RESTORE + "/approval",
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "backupRef": "B-001",
            "approvalRef": "APR-2026-79",
            "reason": "저장소 장애 복구",
            "password": PW,
        },
    )


async def prepare(client: AsyncClient) -> Any:
    return await client.post(
        RESTORE + "/readiness",
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "backupRef": "B-001",
            "approvalRef": "APR-2026-79",
            "preBackupRef": "B-002",
            "impactConfirmed": True,
            "noticeConfirmed": True,
        },
    )


async def restore(client: AsyncClient, validation: str) -> Any:
    return await client.post(
        OPS,
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "operationType": "RESTORE",
            "validationRef": validation,
            "approvalRef": "APR-2026-79",
            "preBackupRef": "B-002",
            "impactConfirmed": True,
            "noticeConfirmed": True,
            "reason": "저장소 장애 복구",
            "password": PW,
        },
    )


async def test_restore_is_run_by_the_requester_after_approval(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """07.02 ⑪-1: 승인은 '승인' 항목만 채우고 실행은 요청한 사람이 한 번 한다"""
    await restore_site(client, db_session, monkeypatch)
    before = (await prepare(client)).json()
    assert before["passed"] is False
    assert {c["type"]: c["result"] for c in before["checks"]}["APPROVAL"] == "FAILED"
    asked = await ask_restore(client)
    assert asked.status_code == 202, asked.text
    ref = asked.json()["approval"]["id"]
    assert code(await ask_restore(client)) == (409, "APPROVAL_PENDING")

    # 시스템관리자의 경로 줄 '백업과 복구 현황'은 링크, 07.01 을 열 수 없는
    # 정책관리자에게는 글자
    crumb = '<a href="/console/system/backups">백업과 복구 현황</a>'
    path = HOST + "/console/system/restore?backup=B-001"
    assert crumb in (await client.get(path)).text

    # 승인하는 정책관리자는 기다리는 요청이 있는 백업의 07.02 만 연다
    assert (await login(client, "pol02")).status_code == 200
    page = (await client.get(path)).text
    assert crumb not in page and "<li>백업과 복구 현황</li>" in page
    assert await todo(client) == [
        ("RESTORE", 1, "/console/system/restore?backup=B-001")
    ]
    url = RESTORE + "?backup="
    seen = await client.get(url + "B-001", headers=BROWSER)
    assert seen.json()["approval"]["mine"] is False
    assert (await client.get(url + "B-002", headers=BROWSER)).status_code == 403
    page = await client.get(HOST + "/console/system/restore?backup=B-001")
    assert page.status_code == 200
    assert (await client.get(API + "/backups", headers=BROWSER)).status_code == 403
    assert (await act(client, ref, "approve")).status_code == 200
    assert await audit(db_session, "EVT-RESTORE-RUN") == []
    assert (await client.get(url + "B-001", headers=BROWSER)).status_code == 403

    assert (await login(client, "sys01")).status_code == 200
    shown = (await client.get(url + "B-001", headers=BROWSER)).json()
    assert shown["approved"]["decidedName"] == "정책2" and shown["approval"] is None
    ready = (await prepare(client)).json()
    assert ready["passed"] is True, ready
    ran = await restore(client, ready["ref"])
    assert ran.status_code == 201, ran.text
    [event] = await audit(db_session, "EVT-RESTORE-RUN")
    assert event["twoPerson"] is True
    assert event["approvedBy"] != event["executor"] == event["approvalRequestedBy"]
    row = await db_session.get(ApprovalRequest, ref, populate_existing=True)
    assert row is not None and row.result_ref == ran.json()["ref"]
    # 한 번 쓴 승인으로는 다시 준비하지 못한다
    assert (await prepare(client)).json()["passed"] is False


async def test_restore_approval_is_not_usable_when_the_backup_changes(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await restore_site(client, db_session, monkeypatch)
    ref = (await ask_restore(client)).json()["approval"]["id"]
    assert (await login(client, "pol02")).status_code == 200
    assert (await act(client, ref, "approve")).status_code == 200
    assert (await login(client, "sys01")).status_code == 200
    ready = (await prepare(client)).json()
    await db_session.execute(
        update(BackupRun).where(BackupRun.seq == 1).values(key_ref="HSM-02/slot1")
    )
    await db_session.commit()
    assert code(await restore(client, ready["ref"])) == (409, "APPROVAL_REQUIRED")
    # 승인도 24시간이 지나면 쓸 수 없다
    await db_session.execute(
        update(BackupRun).where(BackupRun.seq == 1).values(key_ref="HSM-01/slot3")
    )
    await db_session.commit()
    assert (await prepare(client)).json()["passed"] is True
    await db_session.execute(
        update(ApprovalRequest).values(decided_at=clock.now() - timedelta(hours=25))
    )
    await db_session.commit()
    assert (await prepare(client)).json()["passed"] is False


async def test_requests_hold_no_patient_values() -> None:
    """표에는 대상의 종류와 번호만 둔다(12-21 PO)"""
    assert set(ApprovalRequest.__table__.columns.keys()) == {
        "id",
        "tenant",
        "kind",
        "target_ref",
        "target_version",
        "state",
        "requested_by",
        "requested_name",
        "reason",
        "approval_ref",
        "request_id",
        "requested_at",
        "expires_at",
        "decided_by",
        "decided_name",
        "decided_at",
        "decide_request",
        "reject_reason",
        "result_ref",
    }
