"""ADM 05.04 운영 알림 기준 (TEST-ADM-ALERT-02 · ALERT-03)

기준은 제품이 임의 수치를 넣지 않는지, 설정 초안 → 03.05 적용을 거치는지,
인터넷이 막혀도 콘솔 알림이 생기는지, 저장 공간이 제한 기준을 넘으면 새 접수가 막히고
질문은 되는지 본다.
계정, 문서, 엔진 응답은 모두 합성이다.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import OpsAlert
from app.models.mediup import DocumentReading, ReadingStatus
from app.services import solution_status
from app.services.console import alert_rules, alerts, intake_limit
from tests.clinician.cases_helpers import person, signed_in
from tests.console.conftest import API, BROWSER, HOST, ORG, login, make
from tests.console.test_jobs import audit, new_case, team
from tests.console.test_policy import apply_now, apply_service

RULES = API + "/settings/alerts"
WARN_TEXT = "경고 기준은 접수 제한 기준 95%보다 낮게 입력해 주세요."


async def staff(db: AsyncSession) -> None:
    await team(db)
    await make(db, "pol01", "정정책", ops=["policy_manager"], dept="의료정보팀")


async def shown(client: AsyncClient) -> dict[str, Any]:
    res = await client.get(RULES, headers=BROWSER)
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def payload(view: dict[str, Any], **over: Any) -> dict[str, Any]:
    """화면이 보내는 모양. over: {type: {필드: 값}}"""
    rules = []
    for rule in view["rules"]:
        item = {k: rule[k] for k in ("type", "threshold", "duration", "recipients")}
        item.update(over.get(rule["type"], {}))
        rules.append(item)
    return {
        "rules": rules,
        "expectedVersion": view["edit"]["version"],
        "requestId": str(uuid4()),
    }


async def alerts_of(db: AsyncSession) -> dict[str, OpsAlert]:
    rows = await db.scalars(select(OpsAlert).where(OpsAlert.tenant == ORG))
    return {r.code: r for r in rows}


async def test_no_preset_numbers_and_roles(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """② 경고 기준 미설정(임의 수치 없음), ⑬ 제한 기준은 표시만. 운영자는 403"""
    await staff(db_session)
    assert (await login(client, "admin01")).status_code == 200
    view = await shown(client)
    by = {r["type"]: r for r in view["rules"]}
    assert view["status"] == "UNSET"
    assert by["STORAGE_WARN"]["threshold"] is None
    assert by["PROCESSING_DELAY"]["threshold"] is None
    assert by["PROCESSING_DELAY"]["duration"] is None
    assert (view["limitPercent"], view["releasePercent"]) == (95, 90)
    assert by["INTAKE_FOLDER_UNREACHABLE"]["recipients"] == ["system_admin"]
    assert by["CUTOFF_PROCESSING"]["recipients"] == ["operator"]
    assert by["SUPERVISOR_ENDING"]["recipients"] == ["account_manager"]
    assert by["FOLDER_FAILED"]["recipients"] == ["system_admin"]
    assert all(r["channels"] == ["CONSOLE"] for r in view["rules"])
    assert view["external"] is False
    # [적용 전 확인](03.05)은 정책관리자만 연다
    assert view["can"]["apply"] is False
    page = await client.get(HOST + "/console/health/alerts", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="alert-rules"' in page.text

    assert (await login(client, "pol01")).status_code == 200
    assert (await shown(client))["can"]["apply"] is True
    assert (await login(client, "ops01")).status_code == 200
    assert (await client.get(RULES, headers=BROWSER)).status_code == 403
    denied = await client.put(RULES, headers=BROWSER, json={})
    assert denied.status_code in (403, 422)
    blocked = await client.get(HOST + "/console/health/alerts", headers=BROWSER)
    assert blocked.status_code == 403


async def test_warning_must_stay_below_the_limit(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """⑤ 경고 기준을 ⑬ 제한 기준 이상으로 넣으면 저장 오류. ⑥ 두 값은 함께"""
    await staff(db_session)
    assert (await login(client, "pol01")).status_code == 200
    view = await shown(client)
    res = await client.put(
        RULES, headers=BROWSER, json=payload(view, STORAGE_WARN={"threshold": 95})
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "WARN_NOT_BELOW_LIMIT"
    assert res.json()["error"]["message"] == WARN_TEXT
    res = await client.put(
        RULES, headers=BROWSER, json=payload(view, PROCESSING_DELAY={"threshold": 30})
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "DELAY_INCOMPLETE"
    res = await client.put(
        RULES, headers=BROWSER, json=payload(view, FOLDER_FAILED={"recipients": []})
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "RECIPIENT_REQUIRED"
    # 외부 전달 경로는 받지 않는다(병원 승인 뒤 별도 구축)
    body = payload(view)
    body["rules"][0]["channels"] = ["SMS"]
    assert (await client.put(RULES, headers=BROWSER, json=body)).status_code == 422
    assert (await shown(client))["edit"]["state"] == "applied"


async def test_draft_then_apply_through_0305(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """⑩ 설정 초안 저장 → ⑪ 03.05 적용. 01.01 저장 공간 타일이 그 기준을 쓴다"""
    import shutil

    await staff(db_session)
    assert (await login(client, "pol01")).status_code == 200
    view = await shown(client)
    res = await client.put(
        RULES,
        headers=BROWSER,
        json=payload(
            view,
            STORAGE_WARN={"threshold": 85, "recipients": ["system_admin"]},
            PROCESSING_DELAY={"threshold": 30, "duration": 10},
            SUPERVISOR_ENDING={"recipients": ["operator"]},
        ),
    )
    assert res.status_code == 200, res.text
    saved = res.json()
    assert saved["edit"]["state"] == "draft"
    assert saved["status"] == "UNSET"
    draft = await audit(db_session, "EVT-ALERT-RULE-CHANGE")
    assert [d["stage"] for d in draft] == ["DRAFT"]
    assert {i["item"] for i in draft[0]["items"]} >= {
        "storageWarnPercent",
        "delayMinutes",
        "delaySustainMinutes",
        "recipients.STORAGE_WARN",
        "recipients.SUPERVISOR_ENDING",
    }

    await apply_now(client)
    applied = await shown(client)
    assert applied["status"] == "APPLIED"
    assert {r["type"]: r["threshold"] for r in applied["applied"]}["STORAGE_WARN"] == 85
    assert [d["stage"] for d in await audit(db_session, "EVT-ALERT-RULE-CHANGE")] == [
        "DRAFT",
        "APPLIED",
    ]

    class Disk:
        total, used, free = 100 * 1024**3, 84 * 1024**3, 16 * 1024**3

    monkeypatch.setattr(shutil, "disk_usage", lambda path: Disk())
    assert (await login(client, "admin01")).status_code == 200
    home = (await client.get(API + "/overview", headers=BROWSER)).json()
    tile = next(t for t in home["tiles"] if t["key"] == "storage")
    # 05.04 를 정했으면 그 기준(85%). 84% 는 정상
    assert (tile["warnPercent"], tile["status"]) == (85, "OK")
    rules = await alert_rules.applied(db_session, ORG)
    assert rules.receivers(alert_rules.SUPERVISOR_ENDING) == {"operator"}


async def test_console_alerts_without_internet(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-ALERT-02: 엔진 연결이 끊겨도 콘솔 알림은 생기고 01.01 에 보인다.
    기준을 넣지 않은 알림(저장 공간 경고, 처리 지연)은 생기지 않는다"""
    people = await team(db_session)
    monkeypatch.setattr(solution_status, "worker_state", lambda: (True, 5.0))
    down = solution_status.Probe(  # type: ignore[arg-type]
        "error", "연결 실패 ConnectTimeout", None, datetime.now(UTC)
    )
    monkeypatch.setattr(solution_status, "recent_engine_probe", lambda: down)
    monkeypatch.setattr(solution_status, "last_engine_probe", lambda: down)
    old = datetime.now(UTC) - timedelta(hours=3)
    await new_case(
        db_session, people["kim"], 1, readings=(ReadingStatus.QUEUED,), created=old
    )

    await alert_rules.check(db_session, ORG, force=True, percent=93)
    found = await alerts_of(db_session)
    assert set(found) == {alert_rules.ENGINE_DOWN}
    assert found[alert_rules.ENGINE_DOWN].level == "CRITICAL"
    # 같은 원인이 열려 있으면 확인 간격마다 재발을 쌓지 않는다
    await alert_rules.check(db_session, ORG, force=True, percent=93)
    assert len(await alerts_of(db_session)) == 1

    assert (await login(client, "ops01")).status_code == 200
    home = await client.get(API + "/overview", headers=BROWSER)
    codes = [t.get("code") for t in home.json()["todos"] if t["type"] == "ALERT"]
    assert alert_rules.ENGINE_DOWN in codes
    assert "홍길순" not in home.text


async def test_delay_and_storage_alerts_follow_the_rules(
    db_session: AsyncSession, monkeypatch: Any
) -> None:
    """⑤ ⑥: 기준을 넘고 지속 조건을 채우면 알림. 본문은 코드와 건수만"""
    people = await team(db_session)
    monkeypatch.setattr(solution_status, "recent_engine_probe", lambda: None)
    await apply_service(
        db_session,
        alert_rules.AREA,
        storageWarnPercent=80,
        delayMinutes=60,
        delaySustainMinutes=15,
    )
    await db_session.commit()
    old = datetime.now(UTC) - timedelta(hours=2)
    await new_case(
        db_session, people["kim"], 1, readings=(ReadingStatus.QUEUED,), created=old
    )
    await alert_rules.check(db_session, ORG, force=True, percent=81)
    found = await alerts_of(db_session)
    assert set(found) == {alert_rules.STORAGE_WARN}
    # 지연이 지속 조건(15분)만큼 이어지면 알림
    watch = alert_rules._watch[ORG]
    assert watch.delayed_since is not None
    watch.delayed_since -= timedelta(minutes=15)
    await alert_rules.check(db_session, ORG, force=True, percent=81)
    found = await alerts_of(db_session)
    assert alert_rules.PROCESSING_DELAY in found

    # 01.02 Q-174: 조건이 풀린 것을 재면 해결. 사용률을 못 읽으면(None) 그대로
    await db_session.execute(
        update(DocumentReading).values(status=ReadingStatus.FAILED)
    )
    await db_session.commit()
    await alert_rules.check(db_session, ORG, force=True, percent=None)
    db_session.expire_all()
    found = await alerts_of(db_session)
    assert found[alert_rules.STORAGE_WARN].status == alerts.OPEN
    assert found[alert_rules.PROCESSING_DELAY].status == alerts.RESOLVED
    await alert_rules.check(db_session, ORG, force=True, percent=79)
    db_session.expire_all()
    assert (await alerts_of(db_session))[alert_rules.STORAGE_WARN].status == (
        alerts.RESOLVED
    )


async def test_storage_full_limits_intake_but_not_questions(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-ALERT-03: 95% 이상이면 의료진 03.02 화면 C(저장 공간 부족), 질문은
    그대로. 90% 아래로 내려가야 풀린다"""
    monkeypatch.setattr(solution_status, "recent_engine_probe", lambda: None)
    await person(db_session, "doc01", "김의료")
    await alert_rules.check(db_session, ORG, force=True, percent=96)
    limit = await intake_limit.status(db_session, ORG)
    assert limit.reason == intake_limit.STORAGE_FULL
    assert limit.limits(intake_limit.INTAKE)
    assert not limit.limits("chat")
    assert alert_rules.STORAGE_FULL in await alerts_of(db_session)
    h = await signed_in(client, "doc01")
    setup = await client.get(HOST + "/api/v1/clinician/intake/setup", headers=h)
    assert setup.json()["newIntake"]["allowed"] is False
    assert setup.json()["newIntake"]["reason"] == "STORAGE_FULL"
    assert "chat" not in setup.json()["newIntake"]["limitedScopes"]

    # 90% 이상이면 그대로, 아래로 내려가면 풀림
    await alert_rules.check(db_session, ORG, force=True, percent=92)
    assert (await intake_limit.status(db_session, ORG)).reason == "STORAGE_FULL"
    db_session.expire_all()
    full = (await alerts_of(db_session))[alert_rules.STORAGE_FULL]
    assert full.status == alerts.OPEN
    await alert_rules.check(db_session, ORG, force=True, percent=89)
    assert (await intake_limit.status(db_session, ORG)).allowed is True
    # 01.02 Q-174: 접수 제한을 풀면 알림은 해결
    db_session.expire_all()
    full = (await alerts_of(db_session))[alert_rules.STORAGE_FULL]
    assert full.status == alerts.RESOLVED
    setup = await client.get(HOST + "/api/v1/clinician/intake/setup", headers=h)
    assert setup.json()["newIntake"]["allowed"] is True
    events = [e["event"] for e in await audit(db_session, "INTAKE_LIMIT_STARTED")]
    assert events == ["INTAKE_LIMIT_STARTED"]
    assert await audit(db_session, "INTAKE_LIMIT_ENDED")
