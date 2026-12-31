"""ADM 07.01 백업과 복구 현황, 07.05 백업 범위와 일정, 07.02 복구 영향 확인

TEST-ADM-BKP-01: 백업 생성 완료와 복구 검증 미실시를 구별한다.
TEST-ADM-BKP-02: DB와 문서 백업 시점이 다르거나 키가 없으면 알린다(키 누락은 저장 거부).
TEST-ADM-REST-01: 키 누락이면 복구를 준비하지 않고, 복구 시점 이후 데이터 영향을 알린다.
백업 보고는 백업 작업이 부르는 명령(app.console_report)으로 보낸다.
자료는 모두 합성이다.
"""

from datetime import time, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import BackupRun, ProcessingJob
from app.services import clock
from app.services.console import backups, overview, retention
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    ORG,
    Freeze,
    login,
    past_day,
    setting,
)
from tests.console.system_helpers import (
    admin,
    backup_argv,
    events,
    report_backup,
    vendor_login,
)

BACKUPS = API + "/backups"
POLICY = API + "/backups-policy"
RESTORE = API + "/restore"

DAILY = {
    "schedule": {"cycle": "DAILY", "time": "02:00", "weekday": None},
    "storage": "SEPARATE",
    "keyRef": "HSM-01/slot3",
    "restoreTest": {"cycle": "QUARTERLY", "next": None},
}


def policy_body(version: int, **over: object) -> dict[str, object]:
    body: dict[str, object] = {
        **DAILY,
        "expectedVersion": version,
        "requestId": str(uuid4()),
    }
    body.update(over)
    return body


async def test_a_created_backup_is_not_shown_as_restore_verified(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-ADM-BKP-01"""
    day = past_day()
    frozen(day, time(9, 0))
    await admin(client, db_session)
    empty = (await client.get(BACKUPS, headers=BROWSER)).json()
    # 받은 보고가 없으면 '확인 불가'이고 완료로 그리지 않는다
    assert empty["summary"] == {
        "last": None,
        "collected": False,
        "verified": None,
        "storage": None,
    }
    assert empty["items"] == [] and empty["policyStatus"] == "UNSET"

    request = str(uuid4())
    assert await report_backup(monkeypatch, *backup_argv(**{"--request-id": request}))
    # 같은 백업 작업 번호를 다시 보고해도 기록과 감사는 한 번
    assert await report_backup(
        monkeypatch, *backup_argv(**{"--request-id": request})
    ) == ("B-001")
    view = (await client.get(BACKUPS, headers=BROWSER)).json()
    last = view["summary"]["last"]
    assert last["ref"] == "B-001" and last["result"] == "CREATED"
    assert last["verifyState"] == "NONE" and view["summary"]["verified"] is None
    assert last["restorable"] and not last["keyMissing"]
    assert len(view["items"]) == 1
    assert [e["backupRef"] for e in await events(db_session, "EVT-BACKUP-RUN")] == [
        "B-001"
    ]

    res = await client.post(
        BACKUPS + "/B-001/verify",
        headers=BROWSER,
        json={"version": 1, "result": "PASSED", "testedOn": day.isoformat()},
    )
    assert res.status_code == 200, res.text
    after = (await client.get(BACKUPS, headers=BROWSER)).json()["summary"]
    assert after["verified"]["verifyState"] == "PASSED"
    assert after["verified"]["verifiedOn"] == day.isoformat()
    stale = await client.post(
        BACKUPS + "/B-001/verify",
        headers=BROWSER,
        json={"version": 1, "result": "FAILED", "testedOn": day.isoformat()},
    )
    assert stale.status_code == 409
    future = await client.post(
        BACKUPS + "/B-001/verify",
        headers=BROWSER,
        json={
            "version": 2,
            "result": "PASSED",
            "testedOn": (day + timedelta(days=1)).isoformat(),
        },
    )
    assert future.status_code == 422
    verify = await events(db_session, "EVT-BACKUP-VERIFY")
    assert [e["result"] for e in verify] == ["PASSED"]


async def test_partial_failed_and_key_missing_backups_are_flagged(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """일부 실패 범위, 키 누락(복구 불가)과 01.01 할 일"""
    day = past_day()
    frozen(day, time(9, 0))
    await admin(client, db_session)
    await report_backup(
        monkeypatch, *backup_argv(**{"--result": "PARTIAL", "--failed": "FILES"})
    )
    view = (await client.get(BACKUPS, headers=BROWSER)).json()
    assert view["summary"]["last"]["failedScope"] == ["FILES"]
    assert not view["summary"]["last"]["restorable"]
    todo = await overview.backup_todo(db_session, ORG)
    assert todo is not None and todo["reason"] == "PARTIAL"

    await report_backup(monkeypatch, *backup_argv(**{"--key-ref": ""}))
    last = (await client.get(BACKUPS, headers=BROWSER)).json()["summary"]["last"]
    assert last["keyMissing"] and not last["restorable"]
    todo = await overview.backup_todo(db_session, ORG)
    assert todo is not None and todo["reason"] == "KEY_MISSING"
    assert todo["targetScreen"] == "07.01"
    assert todo["targetQuery"] == "/console/system/backups"


async def test_a_backup_report_that_stops_coming_is_shown_as_unknown(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """'상태 미수집': 정해진 일정에 보고가 오지 않으면 확인 불가(정상 아님)"""
    day = past_day()
    frozen(day, time(2, 30))
    await setting(db_session, backups.AREA, DAILY)
    await admin(client, db_session)
    await report_backup(monkeypatch, *backup_argv())
    assert (await client.get(BACKUPS, headers=BROWSER)).json()["summary"]["collected"]
    # 하루 일정 + 6시간 유예가 지나도 다음 보고가 없다
    frozen(day + timedelta(days=1), time(9, 0))
    assert (await login(client, "sys01")).status_code == 200
    view = (await client.get(BACKUPS, headers=BROWSER)).json()
    assert not view["summary"]["collected"]
    todo = await overview.backup_todo(db_session, ORG)
    assert todo is not None and todo["reason"] == "NOT_COLLECTED"


async def test_engine_storage_backup_is_recorded_once_by_the_operator(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """⑦-1 엔진 저장소: AI 엔진사 수행, 운영콘솔은 수행 기록만"""
    day = past_day()
    now = frozen(day, time(15, 0))
    await admin(client, db_session)
    body = {
        "requestId": str(uuid4()),
        "at": (now - timedelta(hours=1)).isoformat(),
        "result": "CREATED",
        "performer": "최엔진",
        "affiliation": "AI 엔진사",
        "retentionDays": 14,
    }
    first = await client.post(BACKUPS + "/engine", headers=BROWSER, json=body)
    assert first.status_code == 201, first.text
    again = await client.post(BACKUPS + "/engine", headers=BROWSER, json=body)
    assert again.status_code == 200 and again.json()["ref"] == first.json()["ref"]
    assert first.json()["kind"] == "ENGINE" and first.json()["retentionDays"] == 14
    runs = await events(db_session, "EVT-BACKUP-RUN")
    assert len(runs) == 1 and runs[0]["source"] == "MANUAL"
    future = await client.post(
        BACKUPS + "/engine",
        headers=BROWSER,
        json={
            **body,
            "requestId": str(uuid4()),
            "at": (now + timedelta(hours=1)).isoformat(),
        },
    )
    assert future.status_code == 422
    assert future.json()["error"]["code"] == "BACKUP_TIME_FUTURE"
    # 엔진 저장소 기록은 MENINBLOX 백업 요약에 섞이지 않는다
    view = (await client.get(BACKUPS, headers=BROWSER)).json()
    assert view["summary"]["last"] is None and view["engine"]["result"] == "CREATED"


async def test_backup_policy_refuses_a_missing_key_and_warns_on_skew(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-ADM-BKP-02"""
    day = past_day()
    now = frozen(day, time(10, 0))
    await admin(client, db_session)
    first = (await client.get(POLICY, headers=BROWSER)).json()
    assert first["status"] == "UNSET" and first["lastBackup"] is None
    version = first["edit"]["version"]

    no_key = await client.put(
        POLICY, headers=BROWSER, json=policy_body(version, keyRef=None)
    )
    assert no_key.status_code == 422
    err = no_key.json()["error"]
    assert err["code"] == "BACKUP_KEY_MISSING"
    assert err["message"] == backups.KEY_REQUIRED
    no_time = await client.put(
        POLICY,
        headers=BROWSER,
        json=policy_body(
            version, schedule={"cycle": "WEEKLY", "time": "02:00", "weekday": None}
        ),
    )
    assert no_time.json()["error"]["code"] == "BACKUP_WEEKDAY_REQUIRED"

    # 업무 시간 일정은 경고 뒤 확인
    busy = {"cycle": "DAILY", "time": "10:00", "weekday": None}
    warned = await client.put(
        POLICY, headers=BROWSER, json=policy_body(version, schedule=busy)
    )
    assert warned.status_code == 409
    assert warned.json()["error"]["code"] == "BACKUP_SCHEDULE_CONFLICT"
    saved = await client.put(
        POLICY,
        headers=BROWSER,
        json=policy_body(version, schedule=busy, allowConflict=True),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "DRAFT"
    drafts = await events(db_session, "EVT-BACKUP-POLICY-CHANGE")
    assert [e["stage"] for e in drafts] == ["DRAFT"]

    db_at = now - timedelta(hours=8)
    await report_backup(
        monkeypatch,
        *backup_argv(
            **{
                "--db-at": db_at.isoformat(),
                "--files-at": (db_at + timedelta(minutes=95)).isoformat(),
            }
        ),
    )
    view = (await client.get(POLICY, headers=BROWSER)).json()
    assert view["lastBackup"]["skewed"] and view["lastBackup"]["skewMinutes"] == 95


async def test_backup_retention_is_the_one_value_from_0304a(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PO 결정 Q-262: 07.05 ⑦ 은 03.04a '백업' 보존 기간을 읽기만 하고, 07.01 백업
    만료는 이 값으로 계산한다. 07.01 ⑦-1 인프라 백업 보존 기간은 별개"""
    from tests.console.test_policy import apply_service

    day = past_day()
    now = frozen(day, time(10, 0))
    await admin(client, db_session)
    first = (await client.get(POLICY, headers=BROWSER)).json()
    assert first["retention"] == {"duration": None, "unit": "YEAR"}
    assert "retentionDays" not in first["policy"]
    # 07.05 에서는 보존 기간을 받지 않는다
    refused = await client.put(
        POLICY,
        headers=BROWSER,
        json=policy_body(first["edit"]["version"], retentionDays=30),
    )
    assert refused.status_code == 422

    await report_backup(monkeypatch, *backup_argv())
    listed = (await client.get(BACKUPS, headers=BROWSER)).json()
    assert listed["items"][0]["expiresAt"] is None

    classes = retention.defaults()["classes"]
    classes[retention.BACKUP].update(duration=30, unit="DAY", basis="합성 규정 7조")
    await apply_service(db_session, retention.AREA, classes=classes)
    view = (await client.get(POLICY, headers=BROWSER)).json()
    assert view["retention"] == {"duration": 30, "unit": "DAY"}
    listed = (await client.get(BACKUPS, headers=BROWSER)).json()
    item = listed["items"][0]
    expected = clock.aware(
        await db_session.scalar(select(BackupRun.finished_at))  # type: ignore[arg-type]
    ) + timedelta(days=30)
    assert item["expiresAt"] == expected.astimezone(clock.zone()).isoformat()
    detail = (await client.get(f"{BACKUPS}/{item['ref']}", headers=BROWSER)).json()
    assert detail["expiresAt"] == item["expiresAt"]
    assert now < expected


async def test_restore_needs_the_restore_permission_and_blocks_a_missing_key(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-ADM-REST-01"""
    day = past_day()
    now = frozen(day, time(3, 0))
    await report_backup(monkeypatch, *backup_argv(**{"--key-ref": ""}))
    await report_backup(monkeypatch, *backup_argv())
    frozen(day, time(9, 0))
    # 복구 지점(B-001) 이후 처리 작업 한 건
    db_session.add(
        ProcessingJob(
            id=str(uuid4()),
            tenant=ORG,
            seq=1,
            case_id=1,
            kind="INTAKE",
            state="DONE",
            created_at=now + timedelta(hours=1),
        )
    )
    await db_session.commit()

    await admin(client, db_session)
    denied = await client.post(
        RESTORE + "/readiness",
        headers=BROWSER,
        json={"requestId": str(uuid4()), "backupRef": "B-002", "approvalRef": "A-1"},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "RESTORE_PERMISSION_REQUIRED"

    await admin(client, db_session, "restore", login_id="sys02")
    view = (await client.get(RESTORE + "?backup=B-001", headers=BROWSER)).json()
    assert view["can"]["restore"] and view["backup"]["keyMissing"]
    assert view["impact"]["jobsAfter"] == 1
    assert [b["ref"] for b in view["preBackups"]] == ["B-002"]
    body = {
        "requestId": str(uuid4()),
        "backupRef": "B-001",
        "approvalRef": "APR-2026-31",
        "preBackupRef": "B-002",
        "impactConfirmed": True,
        "noticeConfirmed": True,
    }
    res = await client.post(RESTORE + "/readiness", headers=BROWSER, json=body)
    assert res.status_code == 201, res.text
    ready = res.json()
    assert not ready["passed"]
    checks = {c["type"]: c for c in ready["checks"]}
    assert checks["KEY"]["result"] == "FAILED"
    assert checks["KEY"]["detail"] == (
        "암호키를 확인하지 못해 복구를 준비할 수 없습니다."
    )
    assert ready["detail"]["impact"]["jobsAfter"] == 1
    # 같은 requestId 는 한 번만 확인한다
    again = await client.post(RESTORE + "/readiness", headers=BROWSER, json=body)
    assert again.status_code == 200 and again.json()["ref"] == ready["ref"]
    prepared = await events(db_session, "EVT-RESTORE-PREPARE")
    assert len(prepared) == 1 and prepared[0]["result"] == "BLOCKED"
    # 통과하지 못한 준비로는 복구 작업을 시작하지 않는다
    start = await client.post(
        API + "/operations",
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "operationType": "RESTORE",
            "validationRef": ready["ref"],
            "approvalRef": "APR-2026-31",
            "preBackupRef": "B-002",
            "impactConfirmed": True,
            "noticeConfirmed": True,
        },
    )
    assert start.status_code == 409
    assert start.json()["error"]["code"] == "VALIDATION_FAILED"

    unapproved = await client.post(
        RESTORE + "/readiness",
        headers=BROWSER,
        json={
            **body,
            "requestId": str(uuid4()),
            "backupRef": "B-002",
            "approvalRef": "",
            "impactConfirmed": False,
        },
    )
    blocked = {c["type"]: c["result"] for c in unapproved.json()["checks"]}
    assert blocked["APPROVAL"] == "FAILED" and blocked["KEY"] == "PASSED"
    # ⑦-1 확인 칸 둘 가운데 하나라도 비면 막는다(12-21 PO)
    assert blocked["IMPACT"] == "FAILED" and blocked["NOTICE"] == "PASSED"


async def test_external_support_sees_backups_but_records_and_restores_nothing(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """외부 지원(BACKUP 메뉴)은 조회만. 복구 화면과 기록은 막는다(서버 검사)"""
    day = past_day()
    await vendor_login(client, db_session, frozen, day, ["BACKUP"])
    await report_backup(monkeypatch, *backup_argv())
    view = await client.get(BACKUPS, headers=BROWSER)
    assert view.status_code == 200
    assert view.json()["can"] == {"record": False, "restore": False}
    assert (await client.get(POLICY, headers=BROWSER)).status_code == 200
    restore = await client.get(RESTORE + "?backup=B-001", headers=BROWSER)
    assert restore.status_code == 403
    engine = await client.post(
        BACKUPS + "/engine",
        headers=BROWSER,
        json={
            "requestId": str(uuid4()),
            "at": clock.now().isoformat(),
            "result": "CREATED",
            "performer": "외부",
            "affiliation": "AI 엔진사",
        },
    )
    assert engine.status_code == 403
    put = await client.put(POLICY, headers=BROWSER, json=policy_body(0))
    assert put.status_code == 403
    page = await client.get(HOST + "/console/system/backups", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="backups"' in page.text
    blocked = await client.get(HOST + "/console/system/restore", headers=BROWSER)
    assert blocked.status_code == 403


async def test_the_backups_screen_opens_for_the_system_admin(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await admin(client, db_session)
    for path, screen in (
        ("/console/system/backups", "backups"),
        ("/console/system/backups/policy", "backup-policy"),
        ("/console/system/restore?backup=B-001", "restore"),
        ("/console/system/update", "update"),
        ("/console/system/update/apply?package=PKG-001", "update-apply"),
        ("/console/system/setup", "setup"),
        ("/console/system/operations/OPS-001", "operation"),
        ("/console/health/license", "license"),
    ):
        page = await client.get(HOST + path, headers=BROWSER)
        assert page.status_code == 200, path
        assert f'data-screen="{screen}"' in page.text, path


async def test_backup_rows_keep_no_document_or_key_values(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """보고에는 백업 파일 · 키 값 · 문서 내용이 없다(키는 위치 참조만)"""
    await report_backup(monkeypatch, *backup_argv())
    db_session.expire_all()
    row = await db_session.scalar(select(BackupRun))
    assert row is not None and row.key_ref == "HSM-01/slot3"
    assert set(row.scope) <= set(backups.SCOPE)
    kept = {c.name for c in BackupRun.__table__.columns}
    assert not kept & {"content", "file_name", "patient", "key_value"}
