"""ADM 03.04 · 03.04a · 03.08 · 03.08a 보존과 삭제

TEST-ADM-RET-01 · TEST-RET-01 · TEST-ADM-RET-02 · TEST-RET-02. 접수와 계정은 모두
합성 값이다. 환자 이름 · 등록번호 · 파일명은 쓰지 않는다.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, settings
from app.models.audit_events import AuditEvent
from app.models.console import DeletionTrack, HospitalSetting
from app.models.deletion_recovery import DeletionRecovery
from app.models.local_account import LocalAccount
from app.models.mediup import Case, CaseDeletionRequest, CaseState
from app.models.record_question import RecordQuestion
from app.services import clinical_context, clock
from app.services.console import accounts, deletions
from app.services.console import retention as ret
from app.services.mediup import cases, deletion_requests, purge, recovery, tables
from app.services.mediup.actor import Actor
from app.services.mediup.intake import CaseError
from tests.console.conftest import API, BROWSER, ORG, PW, login, make

RET = API + "/settings/retention"
REAL_CLIENT = httpx.AsyncClient
DEL = API + "/deletions"
BASIS = "병원 보존 규정 제3조"
# 실행하는 사람의 사유와 비밀번호 다시 확인(02.04)
CONFIRM = {"reason": "보존 기간 지남", "password": PW}


@pytest.fixture(autouse=True)
def ledger(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "deletion-ledger.jsonl"
    settings.mediup_deletion_ledger = str(path)
    settings.mediup_retention_grace_days = 7
    settings.mediup_two_person_approval = False
    settings.mediup_hold_release_roles = ["security_officer"]
    settings.mediup_hold_release_approval_ref_required = True
    yield path


async def audit(db: AsyncSession, event: str) -> list[dict[str, Any]]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


async def people(db: AsyncSession) -> dict[str, LocalAccount]:
    team = {
        "pol": await make(
            db, "pol01", "정정책", ops=["policy_manager"], dept="의료정보팀"
        ),
        "pol2": await make(
            db, "pol02", "한정책", ops=["policy_manager"], dept="의료정보팀"
        ),
        "sec": await make(
            db, "sec01", "백보안", ops=["security_officer"], dept="의료정보팀"
        ),
        "ops": await make(db, "ops01", "오운영", ops=["operator"], dept="의료정보팀"),
        "kim": await make(
            db, "10231", "김의료", role="clinician", position="SPECIALIST", dept="내과"
        ),
    }
    team["pol"].extra_permissions = ["delete_run"]
    team["pol2"].extra_permissions = ["delete_run"]
    await db.commit()
    return team


async def sealed(db: AsyncSession, owner: LocalAccount, no: int, days: int) -> Case:
    now = datetime.now(UTC)
    case = Case(
        public_id="c_" + uuid4().hex,
        display_scope="hospital",
        display_no=no,
        state=CaseState.SEALED,
        channel="upload",
        clinician_ref=accounts.reference(owner),
        created_by_ref=accounts.reference(owner),
        sealed_at=now - timedelta(days=days),
        idempotency_key=str(uuid4()),
    )
    db.add(case)
    await db.commit()
    return case


async def request_delete(
    db: AsyncSession, case: Case, owner: LocalAccount, days: int = 10
) -> CaseDeletionRequest:
    row = CaseDeletionRequest(
        case_id=case.id,
        reason_code="WRONG_UPLOAD",
        request_source="DIRECT",
        by_display=owner.display,
        by_ref=accounts.reference(owner),
        at=datetime.now(UTC) - timedelta(days=days),
    )
    db.add(row)
    await db.commit()
    return row


def all_classes(duration: Any, unit: str = "DAY", **over: Any) -> list[dict[str, Any]]:
    out = []
    for name in ret.CLASSES:
        item = {
            "dataClass": name,
            "anchorEvent": ret.ANCHORS[name][0],
            "duration": duration,
            "unit": unit,
            "retentionBasis": BASIS if duration is not None else "",
            "approvalRef": "",
        }
        item.update(over.get(name, {}))
        out.append(item)
    return out


async def view(client: AsyncClient) -> dict[str, Any]:
    res = await client.get(RET, headers=BROWSER)
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


async def save(
    client: AsyncClient, classes: list[dict[str, Any]], confirm: bool = False
) -> Any:
    shown = await view(client)
    return await client.put(
        RET,
        headers=BROWSER,
        json={
            "classes": classes,
            "purgeConfirm": confirm,
            "expectedVersion": shown["edit"]["version"],
            "requestId": str(uuid4()),
        },
    )


async def apply_all(
    client: AsyncClient, *, confirmed: bool = True
) -> tuple[dict[str, Any], Any]:
    """03.05 검증과 적용. (검증 결과, 적용 응답)"""
    shown = (await client.get(API + "/settings/apply", headers=BROWSER)).json()
    checked = await client.post(
        API + "/settings/apply/validate",
        headers=BROWSER,
        json={
            "draftId": shown["draftId"],
            "expectedVersion": shown["expectedVersion"],
            "requestId": str(uuid4()),
        },
    )
    assert checked.status_code == 200, checked.text
    body = checked.json()
    res = await client.post(
        API + "/settings/apply",
        headers=BROWSER,
        json={
            "draftId": body["draftId"],
            "validationId": body["validation"]["validationId"],
            "diffHash": body["validation"]["diffHash"],
            "expectedVersion": body["expectedVersion"],
            "reason": "병원 보존 규정 반영",
            "retentionConfirmed": confirmed,
            "password": PW,
            "requestId": str(uuid4()),
        },
    )
    return body, res


async def set_policy(
    client: AsyncClient,
    db: AsyncSession,
    classes: list[dict[str, Any]],
    *,
    confirm: bool = False,
    age_days: int = 30,
) -> None:
    """보존 설정을 적용하고 적용 시각을 age_days 앞으로 돌린다(유예가 지난 상태)"""
    res = await save(client, classes, confirm)
    assert res.status_code == 200, res.text
    _, applied = await apply_all(client)
    assert applied.status_code == 200, applied.text
    await db.execute(
        update(HospitalSetting)
        .where(HospitalSetting.name == ret.AREA)
        .values(applied_at=datetime.now(UTC) - timedelta(days=age_days))
    )
    await db.commit()


async def track_for(db: AsyncSession, case: Case) -> DeletionTrack:
    found = await db.scalar(
        select(DeletionTrack)
        .where(DeletionTrack.case_id == case.id)
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


async def state_of(db: AsyncSession, case: Case) -> str | None:
    found: str | None = await db.scalar(select(Case.state).where(Case.id == case.id))
    return found


async def detail(client: AsyncClient, ref: str) -> dict[str, Any]:
    res = await client.get(f"{DEL}/{ref}", headers=BROWSER)
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


# ---------------------------------------------------------------- 03.04 · 03.04a


async def test_retention_starts_unset_and_only_policy_managers_edit(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """미설정이 기본(제품 기본 일수 없음). 조회는 운영 역할 모두, 편집은 정책관리자"""
    await people(db_session)
    assert (await login(client, "ops01")).status_code == 200
    shown = await view(client)
    assert shown["status"] == "UNSET"
    assert [c["state"] for c in shown["dataClasses"]] == ["UNSET"] * 9
    assert all(c["duration"] is None for c in shown["dataClasses"])
    assert len(shown["rows"]) == 7 and shown["can"]["edit"] is False
    assert shown["purgeConfirm"] is False
    assert await audit(db_session, "RETENTION_POLICY_VIEWED")
    overview = (await client.get(API + "/settings", headers=BROWSER)).json()
    row = next(a for a in overview["areas"] if a["key"] == "retention")
    assert row["status"] == "UNSET"
    assert (await save(client, all_classes(5, "YEAR"))).status_code == 403

    assert (await login(client, "sec01")).status_code == 200
    assert (await save(client, all_classes(5, "YEAR"))).status_code == 403


async def test_retention_draft_rejects_bad_values_with_spec_text(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.04a: 음수 · 비정수 · 지원하지 않는 단위 거부, 근거 필수. 저장은 초안만"""
    await people(db_session)
    assert (await login(client, "pol01")).status_code == 200
    for bad in (-1, 0, 1.5, "3", True):
        res = await save(client, all_classes(bad))
        assert res.status_code == 422, bad
        assert res.json()["error"]["code"] == "RETENTION_DURATION_INVALID"
        assert res.json()["error"]["message"] == "기간은 0보다 큰 정수로 입력해 주세요."
    res = await save(client, all_classes(3, "WEEK"))
    assert res.json()["error"]["code"] == "RETENTION_UNIT_INVALID"
    res = await save(client, all_classes(3, ORIGINAL={"retentionBasis": " "}))
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "RETENTION_BASIS_REQUIRED"
    assert res.json()["error"]["message"] == (
        "설정 출처를 입력해 주세요. 병원 보존 규정이나 승인 문서를 적습니다."
    )
    res = await save(client, all_classes(3, ORIGINAL={"anchorEvent": "RECORDED"}))
    assert res.json()["error"]["code"] == "RETENTION_ANCHOR_INVALID"

    res = await save(
        client, all_classes(10, "YEAR", BACKUP={"duration": 30, "unit": "DAY"})
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["edit"]["state"] == "draft"
    # 적용 전에는 미설정 그대로(03.05 를 거쳐야 바뀐다)
    assert body["status"] == "UNSET"
    # 03.04a ⑫ 지금 적용 중인 기간은 설정 초안이 아니라 적용 값(dataClasses)으로 그린다
    assert all(c["duration"] is None for c in body["dataClasses"])
    assert body["edit"]["classes"]["ORIGINAL"]["duration"] == 10
    saved = await audit(db_session, "EVT-RET-DRAFT")
    assert saved and saved[-1]["items"] and saved[-1]["policyVersion"] is None


async def test_mixed_group_shows_per_class_difference(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.04 표 7행: 묶음 안 기간이 다르면 '종류별 상이'(MIXED)"""
    await people(db_session)
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(10, "YEAR", CHAT={"duration": 3}))
    shown = await view(client)
    assert shown["status"] == "APPLIED"
    rows = {tuple(r["classes"]): r for r in shown["rows"]}
    assert rows[("AI_RESULT", "CHAT")]["duration"] == "MIXED"
    assert rows[("ORIGINAL",)]["duration"] == {"duration": 10, "unit": "YEAR"}


# ---------------------------------------------------------------- 엔진과 판정


async def test_unset_and_locked_requests_are_never_deleted(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-RET-01 · TEST-ADM-RET-02: 미설정과 잠금은 지우지 않고 상태를 남긴다"""
    team = await people(db_session)
    free = await sealed(db_session, team["kim"], 6, 400)
    held = await sealed(db_session, team["kim"], 7, 400)
    await request_delete(db_session, free, team["kim"])
    await request_delete(db_session, held, team["kim"])

    assert await deletions.run(db_session, "hospital") == 0
    first = await track_for(db_session, free)
    assert first.state == ret.HELD_UNSET
    assert first.classes["ORIGINAL"]["state"] == ret.POLICY_UNSET
    assert first.classes["BACKUP"]["state"] == ret.BACKUP_WAITING

    await deletions.place_hold(db_session, "hospital", held.id, "소송 대비", "seed")
    await db_session.commit()
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    assert await deletions.run(db_session, "hospital") == 1
    assert await state_of(db_session, free) == CaseState.PURGED  # type: ignore[union-attr]
    assert await state_of(db_session, held) == CaseState.SEALED  # type: ignore[union-attr]
    locked = await track_for(db_session, held)
    assert locked.state == ret.HELD_LOCK
    assert {v["state"] for k, v in locked.classes.items() if k != "BACKUP"} == {
        ret.LOCKED
    }
    # 서버가 막는다: 잠금 중에는 실행 · 재시도를 받지 않는다
    res = await client.post(
        f"{DEL}/{deletions.label(locked.seq)}/run",
        headers=BROWSER,
        json={"expectedVersion": locked.version, "requestId": str(uuid4()), **CONFIRM},
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "RETENTION_LOCKED"
    assert await state_of(db_session, held) == CaseState.SEALED  # type: ignore[union-attr]
    assert await audit(db_session, "PURGE_EXECUTED")


async def test_expected_impact_matches_actual_targets(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-RET-01: 03.05 의 예상 대상 수 = 유예가 끝난 날 실제로 지운 수"""
    team = await people(db_session)
    old = await sealed(db_session, team["kim"], 1, 400)
    young = await sealed(db_session, team["kim"], 2, 5)
    locked = await sealed(db_session, team["kim"], 3, 400)
    for case in (old, young, locked):
        await request_delete(db_session, case, team["kim"], days=3)
    await deletions.place_hold(db_session, "hospital", locked.id, "보존 필요", "seed")
    await db_session.commit()

    assert (await login(client, "pol01")).status_code == 200
    res = await save(client, all_classes(30, BACKUP={"duration": 30}))
    assert res.status_code == 200
    checked, refused = await apply_all(client, confirmed=False)
    first = checked["validation"]["impacts"][0]
    assert first["kind"] == "RETENTION"
    assert first["count"] == 1 and first["graceDays"] == 7
    assert set(first["shortened"]) == set(ret.CLASSES)
    # 기간이 줄거나 새로 생기면 한 번 더 확인해야 적용된다(Q-75 보완 ⑥)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "RETENTION_CONFIRM_REQUIRED"
    _, applied = await apply_all(client)
    assert applied.status_code == 200, applied.text

    grace_end = datetime.fromisoformat(first["graceEnd"])
    assert (
        await deletions.run(db_session, "hospital", grace_end - timedelta(hours=1)) == 0
    )
    done = await deletions.run(db_session, "hospital", grace_end + timedelta(minutes=1))
    assert done == first["count"]
    assert await state_of(db_session, old) == CaseState.PURGED  # type: ignore[union-attr]
    assert await state_of(db_session, young) == CaseState.SEALED  # type: ignore[union-attr]


async def test_backup_pending_is_never_shown_as_done(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-RET-01: 백업 처리 대기 중에는 완료가 아니다. 백업 기간이 없으면 보류"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 9, 400)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    assert await deletions.run(db_session, "hospital") == 1
    track = await track_for(db_session, case)
    assert track.state == ret.RUNNING
    assert track.classes["BACKUP"]["state"] == ret.BACKUP_PENDING
    assert track.classes["ORIGINAL"]["state"] == ret.DELETED
    shown = await detail(client, deletions.label(track.seq))
    assert shown["state"] == ret.RUNNING and shown["backupDue"]
    listed = (await client.get(DEL + "?filter=done", headers=BROWSER)).json()
    assert listed["rows"] == []

    later = datetime.now(UTC) + timedelta(days=31)
    await deletions.run(db_session, "hospital", later)
    assert (await track_for(db_session, case)).state == ret.DONE

    # 백업 기간을 비우면 완전 삭제 뒤에도 '보류(보존 기간 없음)'
    other = await sealed(db_session, team["kim"], 10, 400)
    await request_delete(db_session, other, team["kim"])
    await set_policy(
        client,
        db_session,
        all_classes(30, BACKUP={"duration": None, "retentionBasis": ""}),
    )
    await deletions.run(db_session, "hospital")
    waiting = await track_for(db_session, other)
    assert waiting.state == ret.HELD_UNSET
    assert waiting.classes["ORIGINAL"]["state"] == ret.DELETED


async def test_backup_restore_reapplies_restrictions_and_purges(
    client: AsyncClient, db_session: AsyncSession, ledger: Path
) -> None:
    """TEST-RET-01: DB 를 백업에서 되살려도 원장으로 접근 제한과 삭제를 다시 적용한다"""
    team = await people(db_session)
    gone = await sealed(db_session, team["kim"], 11, 400)
    asked = await sealed(db_session, team["kim"], 12, 1)
    await request_delete(db_session, gone, team["kim"])
    await request_delete(db_session, asked, team["kim"], days=1)
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    assert await deletions.run(db_session, "hospital") == 1
    text = ledger.read_text(encoding="utf-8")
    assert '"op": "purge"' in text and '"op": "restrict"' in text
    assert "김의료" not in text  # 직원 이름 · 환자 정보는 원장에 없다

    # 되살린 백업: 지운 접수가 살아 있고, 나중 삭제 요청은 없다
    await db_session.execute(
        update(Case).where(Case.id == gone.id).values(state=CaseState.SEALED)
    )
    await db_session.execute(
        delete(CaseDeletionRequest).where(CaseDeletionRequest.case_id == asked.id)
    )
    await db_session.commit()
    assert await cases.open_deletion_request(db_session, asked.id) is None

    assert await deletions.replay(db_session, ORG) == 2
    assert await state_of(db_session, gone) == CaseState.PURGED  # type: ignore[union-attr]
    assert await cases.open_deletion_request(db_session, asked.id) is not None
    assert len(await audit(db_session, "EVT-DELETE-STATE")) >= 2


async def question(db: AsyncSession, case: Case) -> None:
    """대화(기록 질문) 한 건. 합성 문장이다"""
    db.add(
        RecordQuestion(
            id=str(uuid4()),
            case_id=case.id,
            owner=case.clinician_ref,
            assignment_revision=0,
            conversation=str(uuid4()),
            text="합성 질문",
            documents=[],
            version="v1",
            revision_id="r1",
            state="answered",
            answers=[],
            at=datetime.now(UTC),
        )
    )
    await db.commit()


async def chats(db: AsyncSession, case: Case) -> int:
    found = await db.scalar(
        select(func.count())
        .select_from(RecordQuestion)
        .where(RecordQuestion.case_id == case.id)
    )
    return int(found or 0)


async def test_each_data_class_is_deleted_when_its_own_period_ends(
    client: AsyncClient, db_session: AsyncSession, ledger: Path
) -> None:
    """Q-100(12-14 PO 결정): 기간이 짧은 대화는 가장 긴 기간만큼 남지 않는다"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await question(db_session, case)
    # 요청자의 취소 기한(7일)이 지난 요청
    orig = await request_delete(db_session, case, team["kim"], days=8)
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(
        client,
        db_session,
        all_classes(
            3, "YEAR", CHAT={"duration": 30, "unit": "DAY"}, BACKUP={"duration": 30}
        ),
    )
    assert await deletions.run(db_session, "hospital") == 1
    track = await track_for(db_session, case)
    assert track.state == ret.WAITING and track.started_at is not None
    assert track.classes["CHAT"]["state"] == ret.DELETED
    assert track.classes["CHAT"]["at"]
    # 엔진 저장소 행은 먼저 끝나는 종류(대화)와 함께 실행한다. 남은 사본이 없다
    assert track.classes[ret.ENGINE_STORE]["state"] == ret.DELETED
    assert {
        v["state"]
        for k, v in track.classes.items()
        if k not in ("CHAT", "BACKUP", ret.ENGINE_STORE)
    } == {ret.RESTRICTED}
    assert await chats(db_session, case) == 0
    assert await state_of(db_session, case) == CaseState.SEALED  # type: ignore[union-attr]
    assert '"op": "purge_class"' in ledger.read_text(encoding="utf-8")
    executed = (await audit(db_session, "PURGE_EXECUTED"))[-1]
    assert executed["dataClasses"] == ["CHAT"] and executed["policyVersion"] == "P-1"
    moved = [
        e for e in await audit(db_session, "EVT-DELETE-STATE") if e.get("dataClass")
    ]
    assert moved[-1]["dataClass"] == "CHAT" and moved[-1]["after"] == ret.DELETED

    # 한 종류라도 지운 뒤에는 취소도 복구 요청도 받지 않는다(03.08a ⑫)
    shown = await detail(client, "DEL-001")
    assert shown["started"] is True and shown["state"] == ret.WAITING
    res = await client.post(
        f"{DEL}/DEL-001/cancel",
        headers=BROWSER,
        json={
            "reason": "취소",
            "expectedVersion": shown["version"],
            "requestId": str(uuid4()),
        },
    )
    assert res.status_code == 409 and res.json()["error"]["code"] == "PURGE_STARTED"
    person = recovery_person(team["kim"])
    owner = Actor(
        display=team["kim"].display,
        key_fingerprint=None,
        request_id=None,
        clinician_ref=accounts.reference(team["kim"]),
    )
    # 요청 취소는 담당 의료진의 요청(case_access)이 범위를 정한 뒤에 돈다(12-22 PO)
    clinical_context.update(
        db_session, scope=True, subject_ref=owner.clinician_ref, supervisors=()
    )
    with pytest.raises(CaseError) as refused:
        await deletion_requests.cancel(db_session, case, owner)
    # 완전 삭제는 요청자의 취소 기한 뒤에만 시작하므로 기한이 먼저 막는다(12-22 PO)
    assert refused.value.code in ("PURGE_STARTED", "CANCELLATION_NOT_ALLOWED")
    await db_session.rollback()
    await db_session.refresh(case)
    await db_session.refresh(orig)
    with pytest.raises(CaseError) as refused:
        await recovery.request(db_session, case, orig, person, "진료 중")
    assert refused.value.code == "PURGE_STARTED"
    await db_session.rollback()
    await db_session.refresh(case)

    # 처리 상태가 이미 아는 삭제는 다시 적용하지 않는다(재시작마다 기록이 쌓이지 않게)
    assert await deletions.replay(db_session, ORG) == 0
    # 백업에서 되살린 DB(대화가 남고 처리 상태에 삭제가 없음)는 원장으로 다시 지운다
    await question(db_session, case)
    track = await track_for(db_session, case)
    deleted_at = track.parts["CHAT"]["at"]
    track.parts, track.started_at = {}, None
    await db_session.commit()
    assert await deletions.replay(db_session, ORG) == 1
    assert await chats(db_session, case) == 0
    track = await track_for(db_session, case)
    assert track.parts["CHAT"] == {"state": "deleted", "at": deleted_at}
    assert track.started_at is not None

    # 나머지 종류의 기간이 지나면 마지막 실행이 접수를 '파기됨'으로 둔다
    later = datetime.now(UTC) + timedelta(days=3 * 366)
    assert await deletions.run(db_session, "hospital", later) == 1
    assert await state_of(db_session, case) == CaseState.PURGED  # type: ignore[union-attr]
    track = await track_for(db_session, case)
    assert track.purged_at is not None and track.state == ret.RUNNING
    assert {v["state"] for k, v in track.classes.items() if k != "BACKUP"} == {
        ret.DELETED
    }


def test_due_never_comes_before_the_requester_cancel_window() -> None:
    """12-22 PO: 완전 삭제 예정과 실행은 요청 시각 + 7일(요청자 취소 기한) 이후

    접수 20분 뒤 요청한 건에 '접수 완료부터 7일'을 걸면 기간은 요청 + 7일보다 20분
    먼저 끝난다. 예정 시각과 실행 판정 모두 취소 기한까지 미룬다.
    """
    sealed_at = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)
    requested = sealed_at + timedelta(minutes=20)
    window = requested + timedelta(days=deletion_requests.CANCELLATION_DAYS)
    policy = ret.defaults()
    for name in ret.CLASSES:
        policy["classes"][name].update(duration=7, unit="DAY", basis="근거")
    facts = ret.Facts(
        requested_at=requested, sealed_at=sealed_at, last_viewed=None, approved_at=None
    )
    before = ret.evaluate(policy, facts, window - timedelta(minutes=1), None)
    assert before.state == ret.WAITING
    assert before.next_due == window
    assert {before.classes[n]["due"] for n in ret.CASE_CLASSES} == {window}
    assert ret.evaluate(policy, facts, window, None).state == ret.DUE
    # 기간이 취소 기한보다 길면 기간을 따른다
    policy["classes"]["CHAT"].update(duration=30)
    later = ret.evaluate(policy, facts, window, None)
    assert later.classes["CHAT"]["due"] == sealed_at + timedelta(days=30)


async def test_worker_waits_for_the_cancel_window_and_shows_it(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """기간이 이미 지났어도 취소 기한 안에는 자동 실행하지 않고, 03.08 '다음 처리
    예정'은 요청 + 7일이다(12-22 PO)"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 7, 400)
    orig = await request_delete(db_session, case, team["kim"], days=1)
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    window = orig.at.replace(tzinfo=orig.at.tzinfo or UTC) + timedelta(
        days=deletion_requests.CANCELLATION_DAYS
    )
    assert await deletions.run(db_session, "hospital") == 0
    assert await state_of(db_session, case) == CaseState.SEALED  # type: ignore[union-attr]
    track = await track_for(db_session, case)
    assert track.state == ret.WAITING and track.started_at is None
    listed = (await client.get(DEL, headers=BROWSER)).json()
    row = next(r for r in listed["rows"] if r["ref"] == deletions.label(track.seq))
    assert datetime.fromisoformat(row["nextDue"]) == window
    soon = window - timedelta(minutes=1)
    assert await deletions.run(db_session, "hospital", soon) == 0
    assert await state_of(db_session, case) == CaseState.SEALED  # type: ignore[union-attr]
    assert await deletions.run(db_session, "hospital", window) == 1
    assert await state_of(db_session, case) == CaseState.PURGED  # type: ignore[union-attr]


def test_every_case_table_belongs_to_a_class_or_the_last_step() -> None:
    """종류별로 지우는 표와 마지막 단계(purge_case)가 지우는 표가 빠짐없이 나뉜다"""
    owned = {t for names in tables.CLASS_DELETES.values() for t in names}
    assert set(tables.CLASS_DELETES) == set(ret.CASE_CLASSES)
    assert owned <= set(tables.PURGE_DELETES)
    assert set(tables.PURGE_DELETES) - owned == {
        "case_consultations",
        "case_assignments",
        "assignment_requests",
        "identity_checks",
    }


async def test_failed_data_class_is_retried_alone(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.08a ⑪: 실패한 종류만 다시 지운다. 다른 종류는 그대로 지워 둔다"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(
        client,
        db_session,
        all_classes(
            3,
            "YEAR",
            CHAT={"duration": 30, "unit": "DAY"},
            ORIGINAL={"duration": 30, "unit": "DAY"},
            BACKUP={"duration": 30},
        ),
    )
    real = purge.purge_class
    tried: list[str] = []

    async def flaky(db: AsyncSession, row: Case, name: str, by: Any) -> Any:
        tried.append(name)
        if name == "ORIGINAL":
            raise CaseError("STORAGE_DOWN", "mediup.api.case_not_sealed.receiving", 503)
        return await real(db, row, name, by)

    with patch.object(purge, "purge_class", flaky):
        assert await deletions.run(db_session, "hospital") == 1
    track = await track_for(db_session, case)
    assert tried == ["ORIGINAL", "CHAT"]
    assert track.state == ret.PARTIAL_FAILED and track.last_error == "STORAGE_DOWN"
    assert track.classes["ORIGINAL"]["state"] == ret.FAILED
    assert track.classes["CHAT"]["state"] == ret.DELETED

    tried.clear()
    with patch.object(purge, "purge_class", flaky):
        res = await client.post(
            f"{DEL}/DEL-001/retry",
            headers=BROWSER,
            json={
                "expectedVersion": track.version,
                "requestId": str(uuid4()),
                **CONFIRM,
            },
        )
    assert res.status_code == 200, res.text
    assert tried == ["ORIGINAL"]
    tried.clear()
    res = await client.post(
        f"{DEL}/DEL-001/retry",
        headers=BROWSER,
        json={
            "expectedVersion": res.json()["version"],
            "requestId": str(uuid4()),
            **CONFIRM,
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["state"] == ret.WAITING
    assert res.json()["classes"]["ORIGINAL"]["state"] == ret.DELETED
    assert res.json()["lastError"] is None


# ---------------------------------------------------------------- 03.08 · 03.08a


async def test_deletion_list_is_for_policy_and_security_without_patient_data(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "ops01")).status_code == 200
    assert (await client.get(DEL, headers=BROWSER)).status_code == 403

    assert (await login(client, "sec01")).status_code == 200
    listed = (await client.get(DEL, headers=BROWSER)).json()
    assert listed["counts"]["all"] == 1 and listed["counts"]["held"] == 1
    assert listed["tiles"] == {
        "held": 1,
        "heldLock": 0,
        "heldUnset": 1,
        "restore": 0,
        "ready": 0,
        "failed": 0,
    }
    row = listed["rows"][0]
    assert set(row) == {
        "ref",
        "caseNo",
        "requesterRole",
        "requestedAt",
        "state",
        "nextDue",
        "backupDue",
        "version",
    }
    assert row["ref"] == "DEL-001" and row["caseNo"] == 6
    assert row["requesterRole"] == "clinician"
    assert listed["can"] == {"confirmMonth": True, "act": False}
    assert await audit(db_session, "DELETION_REQUEST_VIEWED")
    assert (await client.get(DEL + "?filter=nope", headers=BROWSER)).status_code == 422
    shown = await detail(client, "DEL-001")
    assert "patient" not in str(sorted(shown))
    assert shown["can"]["act"] is False
    assert (await client.get(DEL + "/DEL-999", headers=BROWSER)).status_code == 404


async def test_release_needs_the_separate_release_right(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-RET-02: 해제 권한 없는 삭제 운영자는 잠금을 못 푼다. 해제는 삭제가 아님"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    await deletions.place_hold(db_session, "hospital", case.id, "보존 필요", "seed")
    await db_session.commit()
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(
        client, db_session, all_classes(30, BACKUP={"duration": 30}), confirm=True
    )
    shown = await detail(client, "DEL-001")
    assert shown["state"] == ret.HELD_LOCK and shown["can"]["release"] is False
    body = {
        "holdVersion": shown["hold"]["version"],
        "reason": "소송 종결",
        "approvalRef": "APR-77",
        "requestId": str(uuid4()),
    }
    res = await client.post(f"{DEL}/DEL-001/hold-release", headers=BROWSER, json=body)
    assert res.status_code == 403
    assert res.json()["error"]["message"] == (
        "보존 잠금 해제 권한이 없습니다. 해제 권한자에게 요청해 주세요."
    )

    assert (await login(client, "sec01")).status_code == 200
    missing = {**body, "approvalRef": ""}
    res = await client.post(
        f"{DEL}/DEL-001/hold-release", headers=BROWSER, json=missing
    )
    assert res.status_code == 422
    res = await client.post(
        f"{DEL}/DEL-001/hold-release", headers=BROWSER, json={**body, "holdVersion": 9}
    )
    assert res.status_code == 409
    res = await client.post(f"{DEL}/DEL-001/hold-release", headers=BROWSER, json=body)
    assert res.status_code == 200, res.text
    # 해제 뒤 다시 판정: 확인 모드라 '실행 대기'. 해제만으로 지우지 않는다
    assert res.json()["state"] == ret.READY and res.json()["hold"] is None
    assert await state_of(db_session, case) == CaseState.SEALED  # type: ignore[union-attr]
    again = await client.post(f"{DEL}/DEL-001/hold-release", headers=BROWSER, json=body)
    assert again.status_code == 200
    events = await audit(db_session, "EVT-HOLD-RELEASE")
    assert len(events) == 1 and events[0]["approvalRef"] == "APR-77"
    res = await client.post(
        f"{DEL}/DEL-001/hold-release",
        headers=BROWSER,
        json={**body, "requestId": str(uuid4()), "holdVersion": 2},
    )
    assert res.status_code == 409 and res.json()["error"]["code"] == "NO_HOLD"


async def test_partial_failure_retries_only_with_delete_right(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-RET-02: 일부 실패는 완료가 아니고, 같은 requestId 는 다시 실행하지 않는다"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))

    async def broken(*_: Any, **__: Any) -> None:
        raise CaseError("STORAGE_DOWN", "mediup.api.case_not_sealed.receiving", 503)

    with patch.object(purge, "purge_case", broken):
        assert await deletions.run(db_session, "hospital") == 0
    track = await track_for(db_session, case)
    assert track.state == ret.PARTIAL_FAILED and track.last_error == "STORAGE_DOWN"
    listed = (await client.get(DEL + "?filter=failed", headers=BROWSER)).json()
    assert [r["ref"] for r in listed["rows"]] == ["DEL-001"]
    assert (await client.get(DEL + "?filter=done", headers=BROWSER)).json()[
        "rows"
    ] == []

    team["pol"].extra_permissions = []
    await db_session.commit()
    request_id = str(uuid4())
    body = {"expectedVersion": track.version, "requestId": request_id, **CONFIRM}
    res = await client.post(f"{DEL}/DEL-001/retry", headers=BROWSER, json=body)
    assert res.status_code == 403
    team["pol"].extra_permissions = ["delete_run"]
    await db_session.commit()
    calls: list[str] = []
    real = purge.purge_case

    async def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append("x")
        return await real(*args, **kwargs)

    with patch.object(purge, "purge_case", counted):
        res = await client.post(f"{DEL}/DEL-001/retry", headers=BROWSER, json=body)
        assert res.status_code == 200, res.text
        assert res.json()["state"] == ret.RUNNING
        again = await client.post(f"{DEL}/DEL-001/retry", headers=BROWSER, json=body)
        assert again.status_code == 200
    assert calls == ["x"]
    executed = await audit(db_session, "PURGE_EXECUTED")
    assert executed[-1]["trigger"] == "RETRY" and executed[-1]["policyVersion"]


async def test_confirm_mode_waits_for_a_person_and_two_person_rule(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.04 ⑫ · 03.08a ⑭: 확인을 쓰면 실행 대기. 2인 승인이면 다른 사람이 실행"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(
        client, db_session, all_classes(30, BACKUP={"duration": 30}), confirm=True
    )
    assert await deletions.run(db_session, "hospital") == 0
    track = await track_for(db_session, case)
    assert track.state == ret.READY
    # 끈 병원도 사유와 비밀번호 없이는 실행하지 않는다
    bare = {"expectedVersion": track.version, "requestId": str(uuid4())}
    for extra, status in (
        ({"password": PW}, 422),
        ({"reason": "보존 기간 지남"}, 422),
        ({"reason": "보존 기간 지남", "password": "synthetic wrong 1."}, 422),
    ):
        res = await client.post(
            f"{DEL}/DEL-001/run", headers=BROWSER, json={**bare, **extra}
        )
        assert res.status_code == status
    assert res.json()["error"]["code"] == "PASSWORD_MISMATCH"

    settings.mediup_two_person_approval = True
    # 승인할 다른 정책관리자가 없으면 버튼 대신 안내가 보이고 서버도 막는다
    team["pol2"].extra_permissions = []
    await db_session.commit()
    assert (await detail(client, "DEL-001"))["approverMissing"] is True
    res = await client.post(
        f"{DEL}/DEL-001/run", headers=BROWSER, json={**bare, **CONFIRM}
    )
    assert res.status_code == 409 and res.json()["error"]["code"] == "NO_APPROVER"
    team["pol2"].extra_permissions = ["delete_run"]
    await db_session.commit()
    assert (await detail(client, "DEL-001"))["approverMissing"] is False
    body = {"expectedVersion": track.version, "requestId": str(uuid4()), **CONFIRM}
    res = await client.post(f"{DEL}/DEL-001/run", headers=BROWSER, json=body)
    assert res.status_code == 202 and res.json()["approval"]["mine"] is True
    asked_id = res.json()["approval"]["id"]
    res = await client.post(
        f"{DEL}/DEL-001/run", headers=BROWSER, json={**body, "requestId": str(uuid4())}
    )
    assert res.json()["error"]["code"] == "APPROVAL_PENDING"
    assert await state_of(db_session, case) == CaseState.SEALED  # type: ignore[union-attr]

    assert (await login(client, "pol02")).status_code == 200
    res = await client.post(
        f"{API}/approvals/{asked_id}/approve",
        headers=BROWSER,
        json={"password": PW, "requestId": str(uuid4())},
    )
    assert res.status_code == 200, res.text
    assert await state_of(db_session, case) == CaseState.PURGED  # type: ignore[union-attr]
    executed = (await audit(db_session, "PURGE_EXECUTED"))[-1]
    assert executed["trigger"] == "MANUAL"
    assert executed["executor"] == f"operator:hospital:{team['pol2'].subject}"
    steps = await audit(db_session, "EVT-DELETE-STATE")
    asked = (await audit(db_session, "EVT-APPROVAL"))[0]
    ran = next(e for e in steps if e.get("runRequested"))
    assert asked["reason"] == ran["reason"] == "보존 기간 지남"
    assert ran["approvalRequestedBy"] == f"operator:hospital:{team['pol'].subject}"
    assert PW not in str(steps)


async def test_confirm_can_be_turned_off_and_ready_requests_stay(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.04 ⑫-2: 2인 승인을 켠 병원도 확인을 끈다. 실행 대기인 건은 사람이 실행하고
    그 뒤에 기간이 끝나는 건만 서버가 지운다"""
    team = await people(db_session)
    old = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, old, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    classes = all_classes(30, BACKUP={"duration": 30})
    await set_policy(client, db_session, classes, confirm=True)
    # 끈 뒤에 기간이 끝나는 건: 지금은 보존 기간 대기
    late = await sealed(db_session, team["kim"], 7, 5)
    await request_delete(db_session, late, team["kim"], days=1)
    assert await deletions.run(db_session, "hospital") == 0
    assert (await track_for(db_session, old)).state == ret.READY
    assert (await track_for(db_session, late)).state == ret.WAITING

    settings.mediup_two_person_approval = True
    assert (await save(client, classes, confirm=False)).status_code == 200
    checked, asked = await apply_all(client)
    # 끄는 것도 설정 적용이라 다른 정책관리자의 승인을 거친다
    assert asked.status_code == 202
    assert (await view(client))["purgeConfirm"] is True
    listed = await client.get(DEL, headers=BROWSER)
    assert listed.json()["purgeConfirm"] is True, "03.08 안내 문장이 이 값을 쓴다"
    kinds = {i["kind"]: i for i in checked["validation"]["impacts"]}
    assert kinds["PURGE_CONFIRM_OFF"]["count"] == 1
    assert kinds["RETENTION"]["count"] == 0
    assert (await login(client, "pol02")).status_code == 200
    res = await client.post(
        f"{API}/approvals/{asked.json()['twoPerson']['pending']['id']}/approve",
        headers=BROWSER,
        json={"password": PW, "requestId": str(uuid4())},
    )
    assert res.status_code == 200, res.text
    assert (await view(client))["purgeConfirm"] is False

    # 유예 중에도, 유예가 지나도 실행 대기로 남는다
    assert await deletions.run(db_session, "hospital") == 0
    assert (await detail(client, "DEL-001"))["state"] == ret.READY
    later = datetime.now(UTC) + timedelta(days=40)
    assert await deletions.run(db_session, "hospital", later) == 1
    assert await state_of(db_session, late) == CaseState.PURGED  # type: ignore[union-attr]
    assert await state_of(db_session, old) == CaseState.SEALED  # type: ignore[union-attr]
    track = await track_for(db_session, old)
    assert track.state == ret.READY

    # 사람이 실행하고 2인 승인도 그대로 거친다
    body = {"expectedVersion": track.version, "requestId": str(uuid4()), **CONFIRM}
    res = await client.post(f"{DEL}/DEL-001/run", headers=BROWSER, json=body)
    assert res.status_code == 202, res.text
    assert await state_of(db_session, old) == CaseState.SEALED  # type: ignore[union-attr]
    assert (await login(client, "pol01")).status_code == 200
    res = await client.post(
        f"{API}/approvals/{res.json()['approval']['id']}/approve",
        headers=BROWSER,
        json={"password": PW, "requestId": str(uuid4())},
    )
    assert res.status_code == 200, res.text
    assert await state_of(db_session, old) == CaseState.PURGED  # type: ignore[union-attr]
    runs = await audit(db_session, "PURGE_EXECUTED")
    assert [e["trigger"] for e in runs] == ["AUTO", "MANUAL"]


async def test_two_person_value_is_shown_but_not_changed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.04 ⑫-1: 2인 승인은 지금 값만 보인다. 바꾸는 곳은 03.10 ⑮ 하나다"""
    await people(db_session)
    assert (await login(client, "pol01")).status_code == 200
    for value in (False, True):
        settings.mediup_two_person_approval = value
        shown = (await client.get(RET, headers=BROWSER)).json()
        assert shown["twoPersonApproval"] is value
    res = await client.put(
        RET,
        headers=BROWSER,
        json={
            "dataClasses": [],
            "twoPersonApproval": False,
            "expectedVersion": 1,
            "requestId": str(uuid4()),
        },
    )
    assert res.status_code == 422
    assert settings.mediup_two_person_approval is True


def test_two_person_env_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """새 이름과 삭제에만 쓰던 옛 이름을 모두 읽고 기본은 끔"""
    for name in ("MEDIUP_TWO_PERSON_APPROVAL", "MEDIUP_DELETE_TWO_PERSON"):
        monkeypatch.delenv(name, raising=False)
    assert Settings(_env_file=None).mediup_two_person_approval is False
    for name in ("MEDIUP_TWO_PERSON_APPROVAL", "MEDIUP_DELETE_TWO_PERSON"):
        with monkeypatch.context() as env:
            env.setenv(name, "true")
            assert Settings(_env_file=None).mediup_two_person_approval is True


async def test_cancel_and_restore_decisions_before_the_job(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """03.08a ⑫ ⑬: 취소 · 반려는 사유 필수, 반려 뒤 같은 건 복구 요청은 받지 않음"""
    team = await people(db_session)
    first = await sealed(db_session, team["kim"], 6, 400)
    second = await sealed(db_session, team["kim"], 7, 400)
    orig = await request_delete(db_session, first, team["kim"])
    await request_delete(db_session, second, team["kim"])
    db_session.add(
        DeletionRecovery(
            deletion_id=orig.id,
            requested_by=accounts.reference(team["kim"]),
            requested_at=datetime.now(UTC),
            request_reason="진료 중인 기록",
        )
    )
    await db_session.commit()
    assert (await login(client, "pol01")).status_code == 200
    shown = await detail(client, "DEL-001")
    assert shown["state"] == ret.RESTORE_REQUESTED
    assert shown["restore"]["requestedBy"] == "김의료(내과)"
    body = {
        "reason": "",
        "expectedVersion": shown["version"],
        "requestId": str(uuid4()),
    }
    res = await client.post(f"{DEL}/DEL-001/reject", headers=BROWSER, json=body)
    assert res.status_code == 422
    body["reason"] = "병원 규정상 삭제 대상"
    res = await client.post(f"{DEL}/DEL-001/reject", headers=BROWSER, json=body)
    assert res.status_code == 200, res.text
    assert res.json()["state"] == ret.HELD_UNSET
    assert res.json()["restore"]["keepReason"] == "병원 규정상 삭제 대상"
    decided = await audit(db_session, "RESTORE_DECIDED")
    assert decided[-1]["decision"] == "KEEP"
    with pytest.raises(CaseError):
        locked = await recovery.lock_case(
            db_session, first.public_id, recovery.tenant_cases("hospital")
        )
        await recovery.request(
            db_session, locked, orig, recovery_person(team["kim"]), "다시 요청"
        )
    await db_session.rollback()
    await db_session.refresh(orig)
    await db_session.refresh(first)
    await db_session.refresh(second)

    shown = await detail(client, "DEL-002")
    res = await client.post(
        f"{DEL}/DEL-002/cancel",
        headers=BROWSER,
        json={
            "reason": "잘못 요청했다는 의료진 연락",
            "expectedVersion": shown["version"],
            "requestId": str(uuid4()),
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["state"] == ret.CANCELLED_MANAGER
    assert res.json()["cancel"]["role"] == "MANAGER"
    assert await cases.open_deletion_request(db_session, second.id) is None
    restored = await audit(db_session, "ACCESS_RESTORED")
    assert restored[-1]["by"] == "MANAGER"
    reason = await db_session.scalar(
        select(DeletionRecovery.restore_reason).where(
            DeletionRecovery.deletion_id != orig.id
        )
    )
    assert reason == "잘못 요청했다는 의료진 연락"
    listed = (await client.get(DEL + "?filter=cancelled", headers=BROWSER)).json()
    assert [r["ref"] for r in listed["rows"]] == ["DEL-002"]

    # 완전 삭제를 시작한 뒤에는 취소할 수 없다
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    await deletions.run(db_session, "hospital")
    track = await track_for(db_session, first)
    assert track.purged_at is not None
    res = await client.post(
        f"{DEL}/DEL-001/cancel",
        headers=BROWSER,
        json={
            "reason": "취소",
            "expectedVersion": track.version,
            "requestId": str(uuid4()),
        },
    )
    assert res.status_code == 409 and res.json()["error"]["code"] == "PURGE_STARTED"


def recovery_person(row: LocalAccount) -> Any:
    class Person:
        reference = accounts.reference(row)

    return Person()


async def test_monthly_purge_result_is_confirmed_by_security(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    await deletions.run(db_session, "hospital")
    track = await track_for(db_session, case)
    # 지난달은 병원 시간대로 센다. 1일 0시 ~ 9시(UTC 로는 앞 달)에도 같은 달이다
    local = clock.now().astimezone(clock.zone())
    last_month = (local.replace(day=1, hour=12) - timedelta(days=3)).astimezone(UTC)
    track.purged_at = last_month
    track.parts = {
        name: {**part, "at": last_month.isoformat()}
        for name, part in track.parts.items()
    }
    await db_session.commit()
    month = deletions.month_of(last_month)
    listed = (await client.get(DEL, headers=BROWSER)).json()
    assert listed["month"] == {
        "month": month,
        "count": 1,
        "solo": 0,
        "confirmed": None,
    }
    purged = (await client.get(DEL + "/purged", headers=BROWSER)).json()
    assert purged["rows"][0]["ref"] == "DEL-001"
    assert purged["rows"][0]["policyVersion"] == "P-1"
    assert purged["rows"][0]["classes"] == list(ret.CASE_CLASSES)
    body = {"month": month, "requestId": str(uuid4())}
    res = await client.post(DEL + "/purged/confirm", headers=BROWSER, json=body)
    assert res.status_code == 403
    assert (await login(client, "sec01")).status_code == 200
    res = await client.post(DEL + "/purged/confirm", headers=BROWSER, json=body)
    assert res.status_code == 200, res.text
    assert res.json()["month"]["confirmed"]["name"] == "백보안"
    confirmed = await audit(db_session, "PURGE_RESULT_CONFIRMED")
    assert confirmed[-1]["month"] == month and confirmed[-1]["count"] == 1


async def test_reintake_is_not_blocked_by_a_retention_hold(
    db_session: AsyncSession,
) -> None:
    """TEST-RET-02 · OPEN-CLN-REINTAKE-01: 잠금은 지우는 것만 막는다(재접수 허용)"""
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await request_delete(db_session, case, team["kim"])
    await deletions.place_hold(db_session, "hospital", case.id, "보존 필요", "seed")
    await db_session.commit()
    again = Case(
        public_id="c_" + uuid4().hex,
        display_scope="hospital",
        display_no=7,
        state=CaseState.OPEN,
        channel="upload",
        clinician_ref=accounts.reference(team["kim"]),
        created_by_ref=accounts.reference(team["kim"]),
        replaces_case_id=case.id,
        idempotency_key=str(uuid4()),
    )
    db_session.add(again)
    await db_session.commit()
    assert again.id is not None
    assert await deletions.active_hold(db_session, again.id) is None


async def test_a_request_on_a_released_case_is_still_tracked(
    db_session: AsyncSession,
) -> None:
    """담당 미지정으로 되돌린 건(02.06 ⑦-1)의 삭제 요청도 DEL 번호를 받는다.
    빠지면 보존 기간이 지나도 지워지지 않는다(PR 리뷰 준비 영역 3)"""
    from app.services.mediup import assignment_change

    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 41, 30)
    case.clinician_ref = assignment_change.released(ORG)
    await db_session.commit()
    await request_delete(db_session, case, team["kim"])
    await deletions.sync(db_session, ORG)
    track = await track_for(db_session, case)
    assert track.tenant == ORG
    assert [c.id for _, c in await deletions.open_requests(db_session, ORG)] == [
        case.id
    ]


async def other_hospital_case(db: AsyncSession, no: int) -> Case:
    """다른 병원(합성) 접수 건. 담당 참조의 병원 부분만 다르다"""
    case = Case(
        public_id="c_" + uuid4().hex,
        display_scope="hospital",
        display_no=no,
        state=CaseState.SEALED,
        channel="upload",
        clinician_ref="person:other-hospital:doc99",
        created_by_ref="person:other-hospital:doc99",
        sealed_at=datetime.now(UTC) - timedelta(days=400),
        idempotency_key=str(uuid4()),
    )
    db.add(case)
    await db.commit()
    return case


async def test_replay_touches_only_this_hospitals_ledger_lines(
    db_session: AsyncSession, ledger: Path
) -> None:
    """원장 다시 적용은 이 병원으로 적힌 줄의 접수 건만 지운다(PR 리뷰 영역 3)"""
    team = await people(db_session)
    mine = await sealed(db_session, team["kim"], 31, 400)
    theirs = await other_hospital_case(db_session, 32)
    deletions.ledger_write("purge", ORG, mine, ref="DEL-001")
    deletions.ledger_write("purge", "other-hospital", theirs, ref="DEL-001")

    assert await deletions.replay(db_session, ORG) == 1
    assert await state_of(db_session, mine) == CaseState.PURGED
    assert await state_of(db_session, theirs) == CaseState.SEALED


async def test_replay_halts_when_ledger_and_targets_differ(
    db_session: AsyncSession, ledger: Path
) -> None:
    """원장이 이 병원 이름으로 다른 병원 접수를 가리키면 아무것도 지우지 않고 멈춘다"""
    team = await people(db_session)
    mine = await sealed(db_session, team["kim"], 33, 400)
    theirs = await other_hospital_case(db_session, 34)
    deletions.ledger_write("purge", ORG, mine, ref="DEL-001")
    deletions.ledger_write("purge", ORG, theirs, ref="DEL-002")

    assert await deletions.replay(db_session, ORG) == 0
    assert await state_of(db_session, mine) == CaseState.SEALED
    assert await state_of(db_session, theirs) == CaseState.SEALED
    [halted] = [
        e for e in await audit(db_session, "EVT-DELETE-STATE") if e.get("reapplied")
    ]
    assert halted["reapplied"] == "HALTED"
    assert (halted["ledgerCount"], halted["targetCount"]) == (2, 1)


# ---------------------------------------------------------------- 03.08 ⑫ 엔진 저장소


async def with_engine_copy(
    db: AsyncSession,
    case: Case,
    file_id: str,
    jobs: list[str],
    state: str = "failed",
) -> None:
    """읽은 뒤 엔진에서 지우지 못한 사본이 남은 합성 문서 하나(engine_copies)"""
    from app.models.mediup import CaseDocument, EngineCopy

    document_id = 9000 + case.id
    db.add(
        CaseDocument(
            public_id="d_" + uuid4().hex,
            case_id=case.id,
            upload_key=str(uuid4()),
            position=1,
            document_id=document_id,
            source_filename="합성.pdf",
            page_count=1,
            received_at=datetime.now(UTC),
        )
    )
    now = datetime.now(UTC)
    db.add(
        EngineCopy(
            document_id=document_id,
            reading_id=None,
            file_id=file_id,
            job_ids=jobs,
            state=state,
            purged_response_ids=[],
            created_at=now,
            tried_at=now,
            attempts=1,
            due_at=None,
        )
    )
    await db.commit()


def derived(*jobs: tuple[str, str]) -> httpx.Response:
    """별첨2 E: derived 응답 {object, total_count, data:[{id, status, created_at}]}"""
    data = [
        {"id": j, "status": status, "created_at": i}
        for i, (j, status) in enumerate(jobs)
    ]
    return httpx.Response(
        200, json={"object": "list", "total_count": len(data), "data": data}
    )


GONE = httpx.Response(
    404,
    json={
        "error": {
            "code": None,
            "message": "not found",
            "param": None,
            "type": "invalid_request_error",
        }
    },
)


# 취소 경로가 엔진에 없을 때(게이트웨이 invalid_path)
NO_CANCEL_PATH = httpx.Response(
    404, json={"error": {"code": "invalid_path", "type": "invalid_request_error"}}
)


def engine_answers(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[httpx.Response]]
) -> list[str]:
    """호출('GET' 다시 조회 · 'DELETE' 지우기 · 'POST' 작업 취소)마다 차례로 받을
    응답(남으면 마지막 것)"""
    calls: list[str] = []
    used: dict[str, int] = {}

    def serve(request: httpx.Request) -> httpx.Response:
        query = request.url.query.decode()
        calls.append(f"{request.method} {request.url.path}?{query}")
        queue = answers[request.method]
        used[request.method] = used.get(request.method, 0) + 1
        return queue[min(used[request.method], len(queue)) - 1]

    monkeypatch.setattr(settings, "engine_vendor_base_url", "https://studio.test")
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: REAL_CLIENT(*a, transport=httpx.MockTransport(serve), **k),
    )
    return calls


async def engine_case(
    client: AsyncClient, db_session: AsyncSession, jobs: list[str]
) -> Case:
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await with_engine_copy(db_session, case, "file-9", jobs)
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    return case


async def test_r13_purged_then_rechecked_404_completes_engine_storage(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-13 · H-6: 남은 사본을 purge_derived=true 로 지우고 지운 작업 번호를 남긴다.
    다시 조회 전에는 '삭제 확인 중'이라 완료로 넘기지 않고, 60초 뒤 다시 조회가
    404(code null)면 완료. 엔진 쪽 번호와 수만 남고 파일 이름은 없다"""
    case = await engine_case(client, db_session, ["job-1", "job-0"])
    calls = engine_answers(
        monkeypatch,
        {
            "GET": [derived(("job-0", "completed"), ("job-1", "failed")), GONE],
            "DELETE": [
                httpx.Response(
                    200,
                    json={"deleted": True, "purged_response_ids": ["job-1", "job-0"]},
                )
            ],
        },
    )
    assert await deletions.run(db_session, "hospital") == 1
    assert calls == [
        "GET /v2/files/file-9/derived?",
        "DELETE /v2/files/file-9?purge_derived=true",
    ]
    track = await track_for(db_session, case)
    assert track.purged_at is not None
    row = track.classes[ret.ENGINE_STORE]
    assert row["state"] == ret.ENGINE_CHECKING
    assert row["derivedCountBefore"] == 2
    assert row["purgedResponseIds"] == ["job-1", "job-0"]
    assert track.state == ret.RUNNING and track.last_error is None
    assert await audit(db_session, "ENGINE_STORE_DELETED") == []

    # 다시 조회 시각 전에는 부르지 않는다(고정 시계)
    assert await deletions.recheck_engine(db_session, "hospital", clock.now()) == 0
    later = clock.now() + timedelta(seconds=settings.engine_index_settle_seconds + 1)
    assert await deletions.recheck_engine(db_session, "hospital", later) == 1
    track = await track_for(db_session, case)
    row = track.classes[ret.ENGINE_STORE]
    assert row["state"] == ret.DELETED
    assert row["recheck"]["totalCount"] == 0
    [stored] = await audit(db_session, "ENGINE_STORE_DELETED")
    assert stored["result"] == "DELETED"
    # 정리 계기: 03.08 삭제 요청은 RETENTION(Q-302)
    assert stored["cleanupTrigger"] == "RETENTION"
    assert stored["purgedResponseIds"] == ["job-1", "job-0"]
    assert stored["recheckRemaining"] == 0 and stored["derivedCountBefore"] == 2
    assert "합성" not in str(stored)
    shown = await detail(client, "DEL-001")
    assert shown["engine"]["purgedResponseIds"] == ["job-1", "job-0"]
    assert shown["engine"]["recheck"]["totalCount"] == 0
    assert shown["engine"]["conversationsDeleted"] is None


async def test_h6_copies_kept_for_questions_are_deleted_by_the_engine_row(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H-6 예외: 질문 기능을 켠 설치가 남긴 사본(kept)은 03.08 엔진 행이 지운다.
    질문하지 않은 접수 건은 지울 대화가 없어 conversationsDeleted 가 0 이다"""
    from app.models.mediup import EngineCopy

    monkeypatch.setattr(settings, "clinician_chat_enabled", True)
    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await with_engine_copy(db_session, case, "file-9", ["job-1"], state="kept")
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    calls = engine_answers(
        monkeypatch,
        {
            "GET": [derived(("job-1", "completed")), GONE],
            "DELETE": [
                httpx.Response(
                    200, json={"deleted": True, "purged_response_ids": ["job-1"]}
                )
            ],
        },
    )
    assert await deletions.run(db_session, "hospital") == 1
    assert calls == [
        "GET /v2/files/file-9/derived?",
        "DELETE /v2/files/file-9?purge_derived=true",
    ]
    copy = await db_session.scalar(
        select(EngineCopy).where(EngineCopy.file_id == "file-9")
    )
    assert copy is not None and copy.state == "checking"
    later = clock.now() + timedelta(seconds=settings.engine_index_settle_seconds + 1)
    assert await deletions.recheck_engine(db_session, "hospital", later) == 1
    track = await track_for(db_session, case)
    row = track.classes[ret.ENGINE_STORE]
    assert row["state"] == ret.DELETED
    assert row["purgedResponseIds"] == ["job-1"]
    assert row["conversationsDeleted"] == 0
    await db_session.refresh(copy)
    assert copy.state == "deleted"


async def chat_deletion_case(client: AsyncClient, db_session: AsyncSession) -> Case:
    """질문 기능을 켠 설치: 엔진 사본(kept)과 엔진 대화 하나가 있는 삭제 요청 건"""
    from app.models.mediup import EngineConversation

    team = await people(db_session)
    case = await sealed(db_session, team["kim"], 6, 400)
    await with_engine_copy(
        db_session, case, "file-9", ["job-1", "job-c1"], state="kept"
    )
    now = datetime.now(UTC)
    db_session.add(
        EngineConversation(
            case_id=case.id,
            conversation_id="conv-9",
            state="open",
            job_ids=["job-c1"],
            created_at=now,
            used_at=now,
        )
    )
    await db_session.commit()
    await request_delete(db_session, case, team["kim"])
    assert (await login(client, "pol01")).status_code == 200
    await set_policy(client, db_session, all_classes(30, BACKUP={"duration": 30}))
    return case


async def test_i_the_engine_row_deletes_conversations_before_files(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H-6 예외(커밋 I): 질문 기능을 켠 설치는 03.08 에서 엔진 대화를 먼저 지우고
    (대화 기억 끔 머리글) 파일을 purge_derived 로 지운다. 질문 작업(job-c1)은 이 접수
    건 작업으로 알아 '확인 필요'가 되지 않는다. conversationsDeleted 는 지운 대화 수.
    다섯 종류가 다 지나 파기(purge_case)가 엔진 행보다 먼저 돌아도 대화 기록은
    남아(tables.PURGE_KEEPS) 엔진 대화를 지운다"""
    from app.models.mediup import EngineConversation

    monkeypatch.setattr(settings, "clinician_chat_enabled", True)
    case = await chat_deletion_case(client, db_session)
    seen: list[httpx.Request] = []
    answers = {
        "GET": [derived(("job-1", "completed"), ("job-c1", "completed")), GONE],
        "DELETE": [
            httpx.Response(200, json={"id": "conv-9", "deleted": True}),
            httpx.Response(
                200, json={"deleted": True, "purged_response_ids": ["job-1", "job-c1"]}
            ),
        ],
    }
    used: dict[str, int] = {}

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        used[request.method] = used.get(request.method, 0) + 1
        queue = answers[request.method]
        return queue[min(used[request.method], len(queue)) - 1]

    monkeypatch.setattr(settings, "engine_vendor_base_url", "https://studio.test")
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: REAL_CLIENT(*a, transport=httpx.MockTransport(serve), **k),
    )
    assert await deletions.run(db_session, "hospital") == 1
    assert [f"{r.method} {r.url.path}" for r in seen] == [
        "GET /v2/files/file-9/derived",
        "DELETE /v2/conversations/conv-9",
        "DELETE /v2/files/file-9",
    ]
    assert seen[1].headers["X-EngineVendor-Memory-Enabled"] == "false"
    track = await track_for(db_session, case)
    row = track.classes[ret.ENGINE_STORE]
    assert row["state"] == ret.ENGINE_CHECKING
    assert row["conversationsDeleted"] == 1
    talk = await db_session.scalar(select(EngineConversation))
    assert talk is not None and talk.state == "deleted"
    later = clock.now() + timedelta(seconds=settings.engine_index_settle_seconds + 1)
    assert await deletions.recheck_engine(db_session, "hospital", later) == 1
    track = await track_for(db_session, case)
    row = track.classes[ret.ENGINE_STORE]
    assert row["state"] == ret.DELETED and row["conversationsDeleted"] == 1
    [stored] = await audit(db_session, "ENGINE_STORE_DELETED")
    assert stored["conversationsDeleted"] == 1
    assert (await detail(client, "DEL-001"))["engine"]["conversationsDeleted"] == 1


async def test_i_a_conversation_left_keeps_the_files_until_retried(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """대화를 지우지 못하면(두 번 내도 500) 파일을 지우지 않고 엔진 행은 일부 실패
    (ENGINE_CONVERSATION_FAILED). 대화 번호는 다시 시도에 남는다"""
    from app.models.mediup import EngineConversation

    monkeypatch.setattr(settings, "clinician_chat_enabled", True)
    case = await chat_deletion_case(client, db_session)
    calls = engine_answers(
        monkeypatch,
        {
            "GET": [derived(("job-1", "completed"))],
            "DELETE": [httpx.Response(500)],
        },
    )
    await deletions.run(db_session, "hospital")
    assert calls == [
        "GET /v2/files/file-9/derived?",
        "DELETE /v2/conversations/conv-9?",
        "DELETE /v2/conversations/conv-9?",
    ]
    track = await track_for(db_session, case)
    row = track.classes[ret.ENGINE_STORE]
    assert row["state"] == ret.FAILED
    assert (track.parts or {})[ret.ENGINE_STORE]["conversations"] == ["conv-9"]
    assert (track.parts or {})[ret.ENGINE_STORE]["error"] == (
        deletions.ENGINE_CONVERSATION_FAILED
    )
    talk = await db_session.scalar(select(EngineConversation))
    assert talk is not None and (talk.state, talk.code) == ("failed", "500")


async def test_h6_copies_kept_for_questions_do_not_raise_the_24h_alert(
    db_session: AsyncSession,
) -> None:
    """01.02 운영 알림은 24시간 넘게 지우지 못한 사본만 센다. 질문 기능용으로 남긴
    사본은 03.08 에서 지우니 세지 않는다"""
    from app.services import engine_cleanup

    team = await people(db_session)
    first = await sealed(db_session, team["kim"], 6, 400)
    second = await sealed(db_session, team["kim"], 7, 400)
    await with_engine_copy(db_session, first, "file-1", ["job-1"], state="kept")
    await with_engine_copy(db_session, second, "file-2", ["job-2"], state="failed")
    later = datetime.now(UTC) + timedelta(hours=25)
    assert await engine_cleanup.stale(db_session, later) == 1


async def test_r13_jobs_left_on_recheck_are_partial_failure_until_retried(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-13: 다시 조회에 1건이 남으면 '일부 실패, 지원 요청'과 01.01 '삭제 처리
    실패'. [실패 항목 다시 시도]가 다시 지운다"""
    from app.services.console import overview, roles

    case = await engine_case(client, db_session, ["job-1"])
    engine_answers(
        monkeypatch,
        {
            "GET": [derived(("job-1", "completed")), derived(("job-1", "completed"))],
            "DELETE": [
                httpx.Response(200, json={"deleted": True, "purged_response_ids": []})
            ],
        },
    )
    assert await deletions.run(db_session, "hospital") == 1
    later = clock.now() + timedelta(seconds=settings.engine_index_settle_seconds + 1)
    assert await deletions.recheck_engine(db_session, "hospital", later) == 1
    track = await track_for(db_session, case)
    assert track.state == ret.PARTIAL_FAILED
    assert track.last_error == deletions.ENGINE_STORE_FAILED
    assert track.classes[ret.ENGINE_STORE]["state"] == ret.FAILED
    [stored] = await audit(db_session, "ENGINE_STORE_DELETED")
    assert stored["result"] == "FAILED" and stored["recheckRemaining"] == 1
    rows = await overview.deletion_rows(db_session, ORG, frozenset({roles.POLICY}))
    assert rows is not None
    assert [r["type"] for r in rows if r.get("ref") == "DEL-001"] == ["PARTIAL_FAILED"]

    # 다시 시도: 이제 남은 작업이 없다
    engine_answers(monkeypatch, {"GET": [GONE], "DELETE": [GONE]})
    res = await client.post(
        f"{DEL}/DEL-001/retry",
        headers=BROWSER,
        json={"expectedVersion": track.version, "requestId": str(uuid4()), **CONFIRM},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["classes"][ret.ENGINE_STORE]["state"] == ret.DELETED
    assert body["state"] == ret.RUNNING  # 백업 만료 대기
    assert body["lastError"] is None


@pytest.mark.parametrize(
    ("derived_jobs", "delete", "state", "error"),
    [
        # 409 파생 작업 1000건 초과: 다시 내지 않고 일부 실패
        (
            [("job-1", "completed")],
            httpx.Response(
                409,
                json={
                    "error": {
                        "code": "derived_jobs_limit_exceeded",
                        "type": "invalid_request_error",
                    }
                },
            ),
            ret.FAILED,
            "derived_jobs_limit_exceeded",
        ),
        # 이 접수 건이 만들지 않은 작업이 섞임: 진행 중 작업도 취소하지 않고, 지우지
        # 않고 확인 필요
        ([("job-1", "in_progress"), ("job-77", "completed")], None, None, None),
        # 진행 중 작업을 엔진이 취소하지 않으면(경로 없음 404 포함) 지우지 않고
        # 일부 실패(Q-282)
        ([("job-1", "in_progress")], None, ret.FAILED, "ENGINE_JOB_RUNNING"),
    ],
)
async def test_r13_engine_storage_that_cannot_be_settled_is_partial_failure(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    derived_jobs: list[tuple[str, str]],
    delete: httpx.Response | None,
    state: str | None,
    error: str | None,
) -> None:
    case = await engine_case(client, db_session, ["job-1"])
    calls = engine_answers(
        monkeypatch,
        {
            "GET": [derived(*derived_jobs)],
            "DELETE": [delete or GONE],
            "POST": [NO_CANCEL_PATH],
        },
    )
    assert await deletions.run(db_session, "hospital") == 1
    track = await track_for(db_session, case)
    row = track.classes[ret.ENGINE_STORE]
    if delete is None and state is None:
        assert row["state"] == ret.CHECK_REQUIRED
        assert row["error"] == deletions.ENGINE_MIXED
    else:
        assert (row["state"], row["error"]) == (state, error)
    assert track.state == ret.PARTIAL_FAILED
    deletes = [c for c in calls if c.startswith("DELETE")]
    assert len(deletes) == (1 if delete is not None else 0)
    cancels = [c for c in calls if c.startswith("POST")]
    assert len(cancels) == (1 if error == "ENGINE_JOB_RUNNING" else 0)


async def test_a_running_job_is_cancelled_before_the_engine_copy_is_deleted(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """03.08 ⑫: 진행 중 작업은 취소한 뒤 지운다(ENGINE_CANCEL_PATH, [검증 필요]
    Q-282). 섞인 작업이 없는 것을 본 뒤에 취소하고, 취소한 작업 번호를 감사에 남긴다"""
    case = await engine_case(client, db_session, ["job-1", "job-0"])
    calls = engine_answers(
        monkeypatch,
        {
            "GET": [derived(("job-0", "completed"), ("job-1", "in_progress")), GONE],
            "POST": [httpx.Response(200, json={"id": "job-1", "status": "cancelled"})],
            "DELETE": [
                httpx.Response(
                    200,
                    json={"deleted": True, "purged_response_ids": ["job-1", "job-0"]},
                )
            ],
        },
    )
    assert await deletions.run(db_session, "hospital") == 1
    assert calls == [
        "GET /v2/files/file-9/derived?",
        "POST /v2/responses/job-1/cancel?",
        "DELETE /v2/files/file-9?purge_derived=true",
    ]
    track = await track_for(db_session, case)
    assert track.classes[ret.ENGINE_STORE]["state"] == ret.ENGINE_CHECKING
    later = clock.now() + timedelta(seconds=settings.engine_index_settle_seconds + 1)
    assert await deletions.recheck_engine(db_session, "hospital", later) == 1
    [stored] = await audit(db_session, "ENGINE_STORE_DELETED")
    assert stored["result"] == "DELETED"
    assert stored["cancelledJobIds"] == ["job-1"]


async def test_the_cancel_path_is_an_install_value(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI 엔진사가 다른 취소 경로를 알려 주면 코드 수정 없이 설치 값으로 바꾼다"""
    monkeypatch.setattr(settings, "engine_cancel_path", "/jobs/{id}:cancel")
    case = await engine_case(client, db_session, ["job-1"])
    calls = engine_answers(
        monkeypatch,
        {
            "GET": [derived(("job-1", "in_progress")), GONE],
            "POST": [httpx.Response(202)],
            "DELETE": [httpx.Response(200, json={"purged_response_ids": ["job-1"]})],
        },
    )
    assert await deletions.run(db_session, "hospital") == 1
    assert "POST /v2/jobs/job-1:cancel?" in calls
    assert (await track_for(db_session, case)).classes[ret.ENGINE_STORE][
        "state"
    ] == ret.ENGINE_CHECKING
