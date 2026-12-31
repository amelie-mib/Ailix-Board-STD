"""ADM 07.06 설치와 운영 준비 점검

TEST-ADM-SETUP-01: 인터넷 없이 필수 점검을 하고 결과를 기록한다. ⑮ 기록은 08.01 에
'설치 점검'으로 남는다. 자료는 모두 합성이다.
"""

import json
import socket
from datetime import date, time, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import SetupChecklist
from app.services import agent_service as agent_module
from app.services import clock, engine_cleanup
from app.services.agent_service import CHECKING, AgentJobError
from app.services.console import engine_check, overview, setup
from tests.console.conftest import API, BROWSER, HOST, ORG, Freeze, past_day
from tests.console.system_helpers import admin, events, vendor_login

SETUP = API + "/setup"
INCIDENTS = API + "/incidents"


def item(version: int, state: str = "DONE", **over: object) -> dict[str, object]:
    body: dict[str, object] = {
        "version": version,
        "state": state,
        "owner": "정설치 · 의료정보팀",
        "checkedOn": past_day().isoformat(),
        "evidenceRef": "EV-2026-12",
        "reason": "",
    }
    body.update(over)
    return body


async def test_setup_checks_are_recorded_without_the_internet(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-ADM-SETUP-01"""

    def no_network(*args: object, **kwargs: object) -> None:
        raise OSError("외부망 차단")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    frozen(past_day(), time(10, 0))
    await admin(client, db_session)
    sheet = (await client.get(SETUP, headers=BROWSER)).json()
    assert [i["mark"] for i in sheet["items"]][:3] == ["⑤", "⑥", "⑦"]
    assert {i["state"] for i in sheet["items"]} == {"CHECK"}
    assert not sheet["ready"] and sheet["lastRecord"] is None
    assert set(sheet["groups"].values()) == {"CHECK"}
    assert sheet["hints"]["retentionUnset"]
    version = sheet["version"]

    na = await client.put(
        SETUP + "/items/equipment", headers=BROWSER, json=item(version, "NA")
    )
    assert na.status_code == 422
    assert na.json()["error"]["code"] == "SETUP_NA_NOT_ALLOWED"
    nobody = await client.put(
        SETUP + "/items/equipment", headers=BROWSER, json=item(version, owner="")
    )
    assert nobody.json()["error"]["code"] == "SETUP_OWNER_REQUIRED"
    later = (date.today() + timedelta(days=400)).isoformat()
    future = await client.put(
        SETUP + "/items/equipment", headers=BROWSER, json=item(version, checkedOn=later)
    )
    assert future.status_code == 422
    # ⑬ 보존 기간이 비어 있으면 미설정 사유를 적어야 확인 완료
    retention = await client.put(
        SETUP + "/items/retention", headers=BROWSER, json=item(version)
    )
    assert retention.status_code == 422
    err = retention.json()["error"]
    assert err["code"] == "RETENTION_REASON_REQUIRED"
    assert err["message"] == setup.RETENTION_REASON
    ok = await client.put(
        SETUP + "/items/retention",
        headers=BROWSER,
        json=item(version, reason="병원 규정 확정 전, 1월 보존위원회에서 정함"),
    )
    assert ok.status_code == 200, ok.text
    version = ok.json()["version"]
    stale = await client.put(
        SETUP + "/items/equipment", headers=BROWSER, json=item(version - 1)
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "SETUP_CHANGED"

    problem = await client.put(
        SETUP + "/items/outbound", headers=BROWSER, json=item(version, "PROBLEM")
    )
    version = problem.json()["version"]
    assert problem.json()["groups"]["NETWORK"] == "PROBLEM"
    assert not problem.json()["ready"]
    assert "outbound" in problem.json()["remaining"]["PROBLEM"]

    version = await fill_others(client, sheet, version)
    # ⑳-1 은 엔진 점검으로만 확인 완료(TEST-ADM-SETUP-02). 여기는 인터넷 없이 적는
    # 항목만 보므로 점검 결과를 바로 적어 둔다
    await engine_checked(db_session, ORG)
    done = (await client.get(SETUP, headers=BROWSER)).json()
    assert done["ready"] and done["remaining"] == {"CHECK": [], "PROBLEM": []}
    version = done["version"]

    body = {"requestId": str(uuid4()), "version": version}
    first = await client.post(SETUP + "/record", headers=BROWSER, json=body)
    assert first.status_code == 201, first.text
    assert first.json()["message"] == setup.RECORDED
    ref = first.json()["ref"]
    again = await client.post(SETUP + "/record", headers=BROWSER, json=body)
    assert again.json()["ref"] == ref
    # 다시 누르면 새 기록
    second = await client.post(
        SETUP + "/record",
        headers=BROWSER,
        json={"requestId": str(uuid4()), "version": version},
    )
    assert second.json()["ref"] != ref
    assert (await client.get(SETUP, headers=BROWSER)).json()["lastRecord"] == (
        second.json()["ref"]
    )

    # 08.01 '설치 점검' 기록: 항목별 상태, 확인자, 확인일, 증빙 참조
    listed = (
        await client.get(INCIDENTS + "?type=INSTALL_CHECK", headers=BROWSER)
    ).json()
    assert {r["ref"] for r in listed["items"]} == {ref, second.json()["ref"]}
    assert (await client.get(INCIDENTS, headers=BROWSER)).json()["items"] == []
    found = (await client.get(f"{INCIDENTS}/{ref}", headers=BROWSER)).json()
    assert found["state"] == "CLOSED"
    sheet_kept = found["actions"][0]["checklist"]
    assert len(sheet_kept) == len(setup.ITEMS)
    outbound = next(r for r in sheet_kept if r["key"] == "outbound")
    assert outbound == {
        "key": "outbound",
        "state": "DONE",
        "owner": "정설치 · 의료정보팀",
        "checkedOn": past_day().isoformat(),
        "evidenceRef": "EV-2026-12",
    }
    stages = [e["stage"] for e in await events(db_session, "EVT-SETUP-CHECK")]
    assert stages.count("RECORDED") == 2 and "ITEM" in stages
    created = await events(db_session, "EVT-INCIDENT-CREATE")
    assert [e["type"] for e in created] == ["INSTALL_CHECK", "INSTALL_CHECK"]


async def test_certificates_entered_here_feed_the_license_screen_and_overview(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """⑦ 인증서 만료일(05.03 ⑧, 05.04 만료 30일 전)"""
    day = past_day()
    frozen(day, time(10, 0))
    await admin(client, db_session)
    soon = (day + timedelta(days=20)).isoformat()
    same = await client.put(
        SETUP + "/certificates",
        headers=BROWSER,
        json={
            "version": 0,
            "certificates": [
                {"name": "웹 인증서", "expiresOn": soon},
                {"name": "웹 인증서", "expiresOn": soon},
            ],
        },
    )
    assert same.status_code == 422
    assert same.json()["error"]["code"] == "CERT_DUPLICATE"
    saved = await client.put(
        SETUP + "/certificates",
        headers=BROWSER,
        json={
            "version": 0,
            "certificates": [
                {"name": "웹 인증서", "expiresOn": soon, "plan": "1월 교체"},
                {
                    "name": "내부 CA",
                    "expiresOn": (day + timedelta(days=400)).isoformat(),
                },
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    certs = {c["name"]: c["status"] for c in saved.json()["certificates"]}
    assert certs == {"웹 인증서": "EXPIRING", "내부 CA": "VALID"}
    license_view = (await client.get(API + "/license", headers=BROWSER)).json()
    assert [c["name"] for c in license_view["certificates"]] == ["웹 인증서", "내부 CA"]
    todo = await overview.license_todo(db_session, ORG)
    assert todo is not None and todo["targetScreen"] == "05.03"
    assert todo["certificates"] == ["웹 인증서"]


async def test_external_support_reads_the_checklist_but_cannot_change_it(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """외부 지원(INSTALL 메뉴)은 조회만 [제안, 보수적]. 기록과 변경은 서버가 막는다"""
    await vendor_login(client, db_session, frozen, past_day(), ["INSTALL"])
    sheet = await client.get(SETUP, headers=BROWSER)
    assert sheet.status_code == 200 and sheet.json()["can"] == {"edit": False}
    # 이 계정 자체가 ⑪ 에서 '사용 중인 외부 지원 임시 계정'으로 보인다
    assert sheet.json()["hints"]["activeVendorAccounts"] == 1
    put = await client.put(SETUP + "/items/equipment", headers=BROWSER, json=item(0))
    assert put.status_code == 403
    rec = await client.post(
        SETUP + "/record",
        headers=BROWSER,
        json={"requestId": str(uuid4()), "version": 0},
    )
    assert rec.status_code == 403
    page = await client.get(HOST + "/console/system/setup", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="setup"' in page.text
    other = await client.get(HOST + "/console/system/backups", headers=BROWSER)
    assert other.status_code == 403


async def test_engine_settings_are_written_as_text_on_item_20(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """H-8 · 07.06 ⑳: 파싱 모드와 위치 단위(location_granularity)를 글로 적는 칸.
    다른 항목에는 남기지 않는다"""
    frozen(past_day(), time(10, 0))
    await admin(client, db_session)
    version = (await client.get(SETUP, headers=BROWSER)).json()["version"]
    saved = await client.put(
        SETUP + "/items/engine_limit",
        headers=BROWSER,
        json=item(version, parseMode="Standard", locationUnit="element"),
    )
    assert saved.status_code == 200, saved.text
    found = {i["key"]: i for i in saved.json()["items"]}
    assert (
        found["engine_limit"]["parseMode"],
        found["engine_limit"]["locationUnit"],
    ) == (
        "Standard",
        "element",
    )
    other = await client.put(
        SETUP + "/items/equipment",
        headers=BROWSER,
        json=item(saved.json()["version"], parseMode="Enhanced"),
    )
    assert "parseMode" not in {i["key"]: i for i in other.json()["items"]}["equipment"]
    too_long = await client.put(
        SETUP + "/items/engine_limit",
        headers=BROWSER,
        json=item(other.json()["version"], parseMode="x" * 41),
    )
    assert too_long.status_code == 422


async def fill_others(client: AsyncClient, sheet: dict[str, Any], version: int) -> int:
    """⑬ · ⑳-1 을 뺀 항목을 확인 완료(연계 미사용은 해당 없음)로 적는다"""
    for i in sheet["items"]:
        if i["key"] in ("retention", engine_check.KEY):
            continue
        state = "NA" if i["naAllowed"] else "DONE"
        res = await client.put(
            SETUP + f"/items/{i['key']}", headers=BROWSER, json=item(version, state)
        )
        assert res.status_code == 200, (i["key"], res.text)
        version = res.json()["version"]
    return int(version)


async def engine_checked(db: AsyncSession, tenant: str) -> None:
    row = await db.get(SetupChecklist, tenant)
    assert row is not None
    items = dict(row.items or {})
    items[engine_check.KEY] = {
        "state": setup.DONE,
        "evidenceRef": "ENGINE_STORE_DELETED",
    }
    row.items = items
    row.version += 1
    await db.commit()


def fake_engine(
    monkeypatch: pytest.MonkeyPatch, *, broken_fails: bool = True, left: int = 0
) -> list[str]:
    """합성 엔진: 작업이 끝나면 지운 기록을 남긴다(agent_service 와 같은 모양)"""
    made: list[str] = []

    async def extract(pdf: bytes, schema: dict[str, Any]) -> dict[str, Any]:
        broken = pdf == engine_check.BROKEN_PDF
        job, file_id = ("job-fail", "file-b") if broken else ("job-done", "file-a")
        made.append(job)
        at = clock.now().isoformat()
        agent_module._keep(
            {
                "fileId": file_id,
                "jobIds": [job],
                "state": CHECKING,
                "purgedResponseIds": [job],
                "deletedAt": at,
                "code": None,
                "triedAt": at,
                "since": at,
            }
        )
        if broken and broken_fails:
            raise AgentJobError("invalid_request_error", "parse", job)
        return {"engine": {"jobId": job, "fileIds": [file_id], "flags": []}}

    async def recheck(file_ids: list[str]) -> list[dict[str, Any]]:
        at = clock.now().isoformat()
        return [
            {"fileId": f, "at": at, "totalCount": left, "code": None} for f in file_ids
        ]

    # 공용 인스턴스의 메서드가 아니라 engine_check 가 쓰는 이름을 바꾼다. client
    # 픽스처도 같은 인스턴스의 extract 를 바꿔, 되돌리는 순서가 꼬이면 가짜가 남는다
    fake = SimpleNamespace(extract=extract, recheck=recheck)
    monkeypatch.setattr(engine_check, "agent_service", fake)
    return made


async def test_engine_cleanup_check_gates_operation_ready(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-ADM-SETUP-02 · R-18: ⑳-1 엔진 사본 정리 확인이 '확인 완료'가 되기 전에는
    '운영 준비 완료'가 보이지 않는다. 합성 완료 작업과 실패 작업을 만들고 지운 작업
    번호와 다시 조회(60초 뒤) 0건을 본다. 감사 기록에는 파일명이 없다"""
    frozen(past_day(), time(10, 0))
    await admin(client, db_session)
    sheet = (await client.get(SETUP, headers=BROWSER)).json()
    assert [i["mark"] for i in sheet["items"]][-2:] == ["⑳", "⑳-1"]
    assert sheet["engineCheck"] is None
    version = await fill_others(client, sheet, sheet["version"])
    reason = item(version, reason="1월 보존위원회에서 정함")
    res = await client.put(SETUP + "/items/retention", headers=BROWSER, json=reason)
    version = res.json()["version"]
    before = (await client.get(SETUP, headers=BROWSER)).json()
    assert not before["ready"]
    assert before["remaining"] == {"CHECK": [engine_check.KEY], "PROBLEM": []}

    # 손으로 확인 완료로 적을 수 없다
    manual = await client.put(
        SETUP + f"/items/{engine_check.KEY}", headers=BROWSER, json=item(version)
    )
    assert manual.status_code == 422
    assert manual.json()["error"]["code"] == "ENGINE_CHECK_REQUIRED"
    early = await client.post(SETUP + "/engine-check/finish", headers=BROWSER)
    assert early.json()["error"]["code"] == "ENGINE_CHECK_NOT_READY"

    made = fake_engine(monkeypatch)
    started = await client.post(SETUP + "/engine-check", headers=BROWSER)
    assert started.status_code == 202, started.text
    assert made == ["job-done", "job-fail"]
    run = (await client.get(SETUP, headers=BROWSER)).json()
    check = run["engineCheck"]
    assert check["state"] == engine_check.SETTLING and not check["settled"]
    assert check["jobIds"] == ["job-done", "job-fail"]
    assert check["purgedResponseIds"] == ["job-done", "job-fail"]
    assert not run["ready"]
    waiting = await client.post(SETUP + "/engine-check/finish", headers=BROWSER)
    assert waiting.status_code == 409
    assert waiting.json()["error"]["code"] == "ENGINE_CHECK_SETTLING"

    frozen(past_day(), time(10, 2))
    finished = await client.post(SETUP + "/engine-check/finish", headers=BROWSER)
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert body["engineCheck"]["state"] == engine_check.FINISHED
    assert body["engineCheck"]["result"] is None
    assert body["engineCheck"]["recheckRemaining"] == 0
    item_view = next(i for i in body["items"] if i["key"] == engine_check.KEY)
    assert item_view["state"] == "DONE"
    assert body["ready"]

    (deleted,) = await events(db_session, "ENGINE_STORE_DELETED")
    assert deleted["scope"] == "SETUP_CHECK"
    # 정리 계기 SETUP_CHECK. 처리 직후 정리 감사에 다시 들어가지 않는다(Q-302)
    assert deleted["cleanupTrigger"] == "SETUP_CHECK"
    assert await engine_cleanup.audit_cases(db_session) == 0
    assert len(await events(db_session, "ENGINE_STORE_DELETED")) == 1
    assert deleted["jobIds"] == ["job-done", "job-fail"]
    assert deleted["recheckRemaining"] == 0
    text = json.dumps(deleted, ensure_ascii=False)
    assert "file-a" not in text and ".pdf" not in text
    stages = [e["stage"] for e in await events(db_session, "EVT-SETUP-CHECK")]
    assert "ENGINE_RUN" in stages


@pytest.mark.parametrize(
    ("broken_fails", "left", "result"),
    [
        (False, 0, "FAILED_JOB_NOT_MADE:COMPLETED"),
        (True, 1, "DERIVED_LEFT"),
    ],
)
async def test_engine_cleanup_check_problems_keep_operation_not_ready(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
    broken_fails: bool,
    left: int,
    result: str,
) -> None:
    """실패 작업을 만들지 못했거나 다시 조회에 남으면 '문제 있음'이다"""
    frozen(past_day(), time(10, 0))
    await admin(client, db_session)
    fake_engine(monkeypatch, broken_fails=broken_fails, left=left)
    await client.post(SETUP + "/engine-check", headers=BROWSER)
    if broken_fails:
        frozen(past_day(), time(10, 2))
        await client.post(SETUP + "/engine-check/finish", headers=BROWSER)
    found = (await client.get(SETUP, headers=BROWSER)).json()
    assert found["engineCheck"]["result"] == result
    state = next(i for i in found["items"] if i["key"] == engine_check.KEY)
    assert state["state"] == "PROBLEM"
    assert not found["ready"]


async def test_the_lockout_rule_must_be_written_down(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """⑯-4 병원의 계정 잠금 기준은 적어야 확인 완료가 된다(12-21 PO)"""
    frozen(past_day(), time(10, 0))
    await admin(client, db_session)
    url = SETUP + "/items/folder_lockout"
    empty = await client.put(url, headers=BROWSER, json=item(0))
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "LOCKOUT_RULE_REQUIRED"
    done = await client.put(url, headers=BROWSER, json=item(0, reason="5회 실패, 30분"))
    found = {i["key"]: i for i in done.json()["items"]}
    assert found["folder_lockout"]["reason"] == "5회 실패, 30분"
    keys = ("folder_ntlm", "folder_encryption", "folder_account", "folder_lockout")
    assert all(found[k]["group"] == "NETWORK" for k in keys)
