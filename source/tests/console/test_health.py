"""ADM 05.01 서비스 및 연계 상태 · 05.02 연계 장애 상세 (TEST-ADM-HL-01 · HL-02)

점검 결과를 받지 못하면 정상으로 그리지 않는지, 마지막 정상과 지금 상태를 섞지 않는지,
다시 확인이 한 번에 하나만 도는지 본다. 엔진 점검과 작업자 박동은 시험용 값으로 바꾼다.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import solution_status
from app.services.console import health, policy
from tests.console.conftest import API, BROWSER, login, make
from tests.console.test_jobs import PATIENT_NAME, audit, team

HOST = "https://test"


def probe(result: str = "ok", *, minutes: int = 0, detail: str = "") -> Any:
    at = datetime.now(UTC) - timedelta(minutes=minutes)
    return solution_status.Probe(result, detail, 200 if result == "ok" else None, at)  # type: ignore[arg-type]


def engine(monkeypatch: Any, recent: Any, last: Any = None) -> None:
    monkeypatch.setattr(solution_status, "recent_engine_probe", lambda: recent)
    monkeypatch.setattr(
        solution_status, "last_engine_probe", lambda: last if last else recent
    )


def steady(monkeypatch: Any) -> None:
    """작업자는 제때 돌고 원본 볼륨은 40%"""
    monkeypatch.setattr(solution_status, "worker_state", lambda: (True, 5.0))
    monkeypatch.setattr(health, "disk_percent", lambda: 40)
    monkeypatch.setattr(health, "_writable", lambda: True)


async def components(client: AsyncClient) -> dict[str, dict[str, Any]]:
    response = await client.get(API + "/health", headers=BROWSER)
    assert response.status_code == 200, response.text
    return {c["id"]: c for c in response.json()["components"]}


async def test_collection_stop_is_never_normal(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-HL-01: 결과를 받지 못하면 '확인 불가'이고 마지막 확인 시각을 보인다"""
    await team(db_session)
    steady(monkeypatch)
    old = probe(minutes=40)
    engine(monkeypatch, None, old)
    assert (await login(client, "admin01")).status_code == 200
    response = await client.get(API + "/health", headers=BROWSER)
    body = response.json()
    parts = {c["id"]: c for c in body["components"]}
    assert parts["SUMMARY"]["status"] == "UNKNOWN"
    assert parts["SUMMARY"]["observedAt"] is not None
    assert body["tiles"]["engine"]["status"] in ("UNKNOWN", "OK") and (
        body["tiles"]["engine"]["status"] == "UNKNOWN"
        or parts["QUESTION"]["status"] == "UNUSED"
    )
    # 작업자 박동이 끊겨도 대기열을 정상으로 그리지 않는다
    monkeypatch.setattr(solution_status, "worker_state", lambda: (False, None))
    parts = await components(client)
    assert parts["QUEUE"]["status"] == "UNKNOWN"
    assert parts["SUMMARY"]["status"] == "UNKNOWN"
    # 표는 구성 요소 8개를 늘 같은 순서로. 병원 연계는 숨기지 않고 '미사용'
    assert list(parts) == list(health.COMPONENTS)
    assert parts["EMR"]["status"] == "UNUSED"
    assert PATIENT_NAME not in response.text
    assert await audit(db_session, "ADMIN_HEALTH_VIEW")


async def test_question_is_separate_from_summary(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """질문만 끈 병원은 질문 행이 '미사용'이고 요약은 그대로 정상(⑥)"""
    await team(db_session)
    steady(monkeypatch)
    engine(monkeypatch, probe())

    async def qa(db: Any) -> bool:
        return False

    monkeypatch.setattr(policy, "qa_allowed", qa)
    assert (await login(client, "ops01")).status_code == 200
    response = await client.get(API + "/health", headers=BROWSER)
    body = response.json()
    parts = {c["id"]: c for c in body["components"]}
    assert parts["SUMMARY"]["status"] == "OK"
    assert parts["QUESTION"]["status"] == "UNUSED"
    assert body["tiles"]["engine"]["status"] == "OK"
    # 운영자는 05.01 만. 상세(05.02)는 링크도 그리지 않고 API 도 403
    assert body["can"]["detail"] is False
    denied = await client.get(API + "/health/SUMMARY", headers=BROWSER)
    assert denied.status_code == 403


async def test_last_normal_is_not_shown_as_current(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-HL-02: 연결이 끊기면 마지막 정상 시각은 남고 지금 상태는 장애"""
    await team(db_session)
    steady(monkeypatch)
    healthy = probe(minutes=3)
    engine(monkeypatch, healthy)
    assert (await login(client, "admin01")).status_code == 200
    first = (await client.get(API + "/health/SUMMARY", headers=BROWSER)).json()
    assert first["currentStatus"] == "OK"
    assert first["lastHealthyAt"] is not None
    last_ok = first["lastHealthyAt"]

    blocked = probe("error", detail="연결 실패 ConnectTimeout")
    engine(monkeypatch, blocked)
    down = (await client.get(API + "/health/SUMMARY", headers=BROWSER)).json()
    assert down["currentStatus"] == "CRITICAL"
    assert down["lastHealthyAt"] == last_ok
    assert down["observedAt"] != last_ok
    assert down["errorCode"] == "ENGINE_TIMEOUT"
    assert {c["name"]: c["result"] for c in down["checks"]}["RESPONSE"] == "TIMEOUT"
    assert down["impact"]["ingest"] == "STOPPED"
    assert down["impact"]["view"] == "CHECK"
    assert down["impact"]["login"] == "NONE"
    assert down["recovered"] is None

    # 수집이 끊기면 '확인 불가'. 마지막 정상은 여전히 앞선 시각
    engine(monkeypatch, None, blocked)
    gone = (await client.get(API + "/health/SUMMARY", headers=BROWSER)).json()
    assert gone["currentStatus"] == "UNKNOWN"
    assert gone["lastHealthyAt"] == last_ok


async def test_recheck_runs_once_and_is_recorded(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """⑧ [다시 확인]: 점검 1회, 진행 중이면 409. 정상으로 돌아오면 복귀 시각"""
    await team(db_session)
    steady(monkeypatch)
    state = {"probe": probe("error", detail="엔진 오류")}
    engine(monkeypatch, state["probe"])
    assert (await login(client, "admin01")).status_code == 200
    down = (await client.get(API + "/health/SUMMARY", headers=BROWSER)).json()
    assert down["currentStatus"] == "CRITICAL"

    calls: list[str] = []

    async def check() -> None:
        calls.append("run")
        state["probe"] = probe()
        engine(monkeypatch, state["probe"])

    monkeypatch.setattr(solution_status, "check_outside", check)
    sent = await client.post(
        API + "/health/SUMMARY/recheck",
        json={"requestId": str(uuid4())},
        headers=BROWSER,
    )
    assert sent.status_code == 200, sent.text
    back = sent.json()
    assert calls == ["run"]
    assert back["currentStatus"] == "OK"
    assert back["recovered"] is not None and back["recovered"]["failedJobs"] == 0
    assert [e["component"] for e in await audit(db_session, "HEALTH_RECHECK")] == [
        "SUMMARY"
    ]
    assert [e["status"] for e in await audit(db_session, "HEALTH_CHECK_RUN")] == ["OK"]

    # 같은 구성 요소를 이미 다시 확인하는 중이면 한 건만
    health._running.add(("hospital", "SUMMARY"))
    try:
        busy = await client.post(
            API + "/health/SUMMARY/recheck",
            json={"requestId": str(uuid4())},
            headers=BROWSER,
        )
    finally:
        health._running.discard(("hospital", "SUMMARY"))
    assert busy.status_code == 409
    assert busy.json()["error"]["code"] == "RECHECK_IN_PROGRESS"
    assert calls == ["run"]

    unknown = await client.get(API + "/health/NOPE", headers=BROWSER)
    assert unknown.status_code == 404


async def test_storage_threshold_and_roles(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """저장소: 경고 기준이 없으면 사용률로 주의를 내지 않고, 95% 이상은 주의"""
    await team(db_session)
    await make(db_session, "policy01", "정정책", ops=["policy_manager"])
    steady(monkeypatch)
    engine(monkeypatch, probe())
    assert (await login(client, "admin01")).status_code == 200
    monkeypatch.setattr(health, "disk_percent", lambda: 90)
    assert (await components(client))["STORAGE"]["status"] == "OK"
    monkeypatch.setattr(health, "disk_percent", lambda: 96)
    storage = (await components(client))["STORAGE"]
    assert storage["status"] == "WARNING"
    assert storage["errorCode"] == "STORAGE_THRESHOLD"
    assert storage["limitPercent"] == 95 and storage["warnPercent"] is None
    full = (await client.get(API + "/health/STORAGE", headers=BROWSER)).json()
    assert full["impact"]["ingest"] == "STOPPED"
    assert full["impact"]["chat"] == "NONE" and full["impact"]["view"] == "AVAILABLE"

    # 정책관리자는 05.01 을 열 수 없다(메뉴 첫 화면은 05.04)
    assert (await login(client, "policy01")).status_code == 200
    assert (await client.get(API + "/health", headers=BROWSER)).status_code == 403


async def test_screens_render(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    await team(db_session)
    assert (await login(client, "admin01")).status_code == 200
    page = await client.get(HOST + "/console/health", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="health"' in page.text
    detail = await client.get(
        HOST + "/console/health/detail?component=SUMMARY", headers=BROWSER
    )
    assert detail.status_code == 200 and 'data-screen="health-detail"' in detail.text
    assert (await login(client, "ops01")).status_code == 200
    blocked = await client.get(HOST + "/console/health/detail", headers=BROWSER)
    assert blocked.status_code == 403
