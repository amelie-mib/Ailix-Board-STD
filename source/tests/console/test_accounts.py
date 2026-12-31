"""ADM 02.01 · 02.02 · 02.05 (TEST-ADM-AC-01, 02, 02a, 02b, TEST-ACCOUNT-01)"""

import logging
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account_control import AccountControl
from app.models.audit_events import AuditEvent
from app.models.clinical_session import ClinicalSession
from app.models.console import AccountSupervisor
from app.models.local_account import LocalAccount
from app.services.console import accounts
from app.services.console import settings as hospital
from tests.console.conftest import (
    API,
    BROWSER,
    HOST,
    PW,
    clinical_login,
    login,
    make,
    manager,
    setting,
)


def today() -> date:
    return accounts.today()


async def supervise(
    db: AsyncSession, subject: LocalAccount, by: LocalAccount, ends_on: date
) -> None:
    db.add(
        AccountSupervisor(
            id=str(uuid4()),
            tenant="hospital",
            subject=subject.subject,
            supervisor=by.subject,
            ends_on=ends_on,
            created_at=datetime.now(UTC),
            actor="seed",
        )
    )
    await db.commit()


async def roster(db: AsyncSession) -> dict[str, LocalAccount]:
    """기획 와이어 02.01 의 사용자 목록(합성)"""
    kim = await make(
        db, "10231", "김의료", role="clinician", position="SPECIALIST", dept="내과"
    )
    park = await make(
        db, "20871", "박전공", role="clinician", position="RESIDENT", dept="내과"
    )
    choi = await make(db, "30412", "최지원", role="support", dept="내과")
    jung = await make(db, "40115", "정접수", role="intake", dept="진료협력센터")
    oh = await make(
        db, "10988", "오의료", role="clinician", position="SPECIALIST", dept="외과"
    )
    prof = await make(
        db, "10234", "박의료", role="clinician", position="SPECIALIST", dept="내과"
    )
    await supervise(db, park, kim, today() + timedelta(days=90))
    await supervise(db, park, prof, today() + timedelta(days=60))
    await supervise(db, choi, kim, today() + timedelta(days=5))
    db.add(AccountControl(subject=accounts.reference(oh), suspended=True))
    await db.commit()
    return {
        "kim": kim,
        "park": park,
        "choi": choi,
        "jung": jung,
        "oh": oh,
        "prof": prof,
    }


async def audit(db: AsyncSession, event: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


async def users(client: AsyncClient, **params: str) -> dict:
    res = await client.get(API + "/users", headers=BROWSER, params=params)
    assert res.status_code == 200, res.text
    assert res.headers["cache-control"] == "no-store"
    return res.json()


# ---------------------------------------------------------------- 02.01


async def test_list_uses_the_clinical_role_wording(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-01"""
    people = await roster(db_session)
    await manager(client, db_session)
    body = await users(client)
    rows = {u["name"]: u for u in body["users"]}
    ending = (today() + timedelta(days=5)).strftime("%m-%d")
    assert rows["김의료"]["roleText"] == "의료진(전문의)"
    assert rows["박전공"]["roleText"] == "의료진(전공의), 담당 교수 2명"
    assert rows["최지원"]["roleText"] == f"진료지원, 담당 교수 1명(~{ending})"
    assert rows["정접수"]["roleText"] == "문서접수"
    assert rows["이운영"]["roleText"] == "운영(계정관리자, 시스템관리자)"
    assert [
        rows[n]["approveText"] for n in ("김의료", "박전공", "최지원", "정접수")
    ] == [
        "있음",
        "없음",
        "–",
        "–",
    ]
    assert rows["오의료"]["statusText"] == "접근 중지"
    assert rows["오의료"]["statusTone"] == "error"
    assert rows["김의료"]["statusText"] == "사용 중"
    names = [u["name"] for u in body["users"]]
    assert names == sorted(names)
    assert body["counts"] == {"all": 7, "suspended": 1, "ending": 1}
    for user in body["users"]:
        assert set(user) >= {"userRef", "loginId", "dept", "approve", "supervisors"}
        detail = await client.get(API + f"/users/{user['userRef']}", headers=BROWSER)
        assert detail.json()["approveText"] == user["approveText"]
        assert detail.json()["roleText"] == user["roleText"]

    found = await users(client, q="20871")
    assert [u["userRef"] for u in found["users"]] == [people["park"].subject]
    assert [u["name"] for u in (await users(client, role="ops"))["users"]] == ["이운영"]
    assert len((await users(client, dept="내과"))["users"]) == 4
    assert [u["name"] for u in (await users(client, filter="suspended"))["users"]] == [
        "오의료"
    ]
    assert [u["name"] for u in (await users(client, filter="ending"))["users"]] == [
        "최지원"
    ]
    assert (await users(client, q="없는 이름"))["users"] == []
    viewed = await audit(db_session, "USER_LIST_VIEWED")
    assert viewed and any(v["searched"] for v in viewed)
    assert all("20871" not in str(v) and "없는 이름" not in str(v) for v in viewed)


async def test_account_pages_render_for_the_account_manager(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    people = await roster(db_session)
    await manager(client, db_session)
    for path, screen in (
        ("/console/accounts", "accounts"),
        ("/console/accounts/new", "account-new"),
        (f"/console/accounts/{people['park'].subject}", "account-edit"),
    ):
        page = await client.get(HOST + path)
        assert page.status_code == 200, path
        assert f'data-screen="{screen}"' in page.text
        assert 'aria-current="page"' in page.text and 'id="console-menu"' in page.text
        assert "박전공" not in page.text  # 자료는 API 로만
    home = await client.get(HOST + "/console")
    assert home.status_code == 303 and home.headers["location"] == "/console/accounts"


# ---------------------------------------------------------------- 02.02


def change(user: dict, **fields: object) -> dict:
    body: dict[str, object] = {
        "role": user["role"],
        "position": user["clinicalRank"],
        "scopes": user["scopes"],
        "supervisors": [
            {"supervisorRef": s["supervisorRef"], "endsOn": s["endsOn"]}
            for s in user["supervisorList"]
        ],
        "expectedVersion": user["version"],
        "requestId": str(uuid4()),
    }
    if user["approveException"]:
        body["approveException"] = user["approveException"]
    if user["role"] == "none":
        del body["role"]
    body.update(fields)
    return body


async def detail(client: AsyncClient, ref: str) -> dict:
    res = await client.get(API + f"/users/{ref}", headers=BROWSER)
    assert res.status_code == 200, res.text
    return res.json()


async def put(client: AsyncClient, ref: str, body: dict) -> dict:
    res = await client.put(API + f"/users/{ref}", headers=BROWSER, json=body)
    return {**res.json(), "http": res.status_code}


async def test_permission_change_is_enforced_on_the_next_request(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-02 · 02b: 서버가 다음 요청부터 새 권한으로 검사한다"""
    people = await roster(db_session)
    clinical = await clinical_login(client, "20871")
    await manager(client, db_session)
    before = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert "approve" not in before.json()["permissions"]

    park = await detail(client, people["park"].subject)
    assert park["approveText"] == "없음" and park["approveDefault"] is False
    no_reason = await client.put(
        API + f"/users/{park['userRef']}",
        headers=BROWSER,
        json=change(park, approveException={"value": True, "reason": " "}),
    )
    assert no_reason.status_code == 422
    done = await put(
        client,
        park["userRef"],
        change(park, approveException={"value": True, "reason": "합성 사유"}),
    )
    assert done["http"] == 200 and done["approveText"] == "있음(예외)"
    after = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert "approve" in after.json()["permissions"]
    exception = await audit(db_session, "APPROVE_EXCEPTION_SET")
    assert exception[-1]["value"] is True and exception[-1]["reason"] == "합성 사유"

    intake = await put(client, park["userRef"], change(done, role="intake"))
    assert intake["http"] == 200 and intake["roleText"] == "문서접수"
    now = await client.get(HOST + "/api/v1/clinical-account", headers=clinical)
    assert now.json()["permissions"] == ["intake"]
    changed = await audit(db_session, "USER_PERMISSION_CHANGED")
    assert changed[-1]["before"]["role"] == "clinician"
    assert changed[-1]["after"]["role"] == "intake"


async def test_supervisor_assignment_ends_on_the_end_date(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-02a(운영콘솔 쪽): 지정 2명과 종료일, 종료일 다음 날 빠짐"""
    people = await roster(db_session)
    await manager(client, db_session)
    choi = await detail(client, people["choi"].subject)
    ends = (today() + timedelta(days=30)).isoformat()
    body = change(
        choi,
        supervisors=[
            {"supervisorRef": people["kim"].subject, "endsOn": ends},
            {"supervisorRef": people["prof"].subject, "endsOn": ends},
        ],
    )
    result = await put(client, choi["userRef"], body)
    assert result["http"] == 200
    assert result["supervisors"]["count"] == 2
    assert {s["state"] for s in result["supervisorList"]} == {"active"}
    assert result["roleText"] == "진료지원, 담당 교수 2명"
    assigned = await audit(db_session, "SUPERVISOR_ASSIGNED")
    assert {a["supervisor"] for a in assigned} == {
        people["kim"].subject,
        people["prof"].subject,
    }

    await db_session.execute(
        update(AccountSupervisor)
        .where(AccountSupervisor.supervisor == people["prof"].subject)
        .values(ends_on=today() - timedelta(days=1))
    )
    await db_session.commit()
    later = await detail(client, choi["userRef"])
    assert later["supervisors"]["count"] == 1
    assert {s["supervisorRef"]: s["state"] for s in later["supervisorList"]} == {
        people["kim"].subject: "active",
        people["prof"].subject: "ended",
    }


async def test_supervisor_rules(client: AsyncClient, db_session: AsyncSession) -> None:
    people = await roster(db_session)
    await manager(client, db_session)
    park = await detail(client, people["park"].subject)
    tomorrow = (today() + timedelta(days=1)).isoformat()

    def link(ref: str, ends: str = tomorrow) -> dict:
        return change(park, supervisors=[{"supervisorRef": ref, "endsOn": ends}])

    checks = {
        "SUPERVISOR_SELF": link(people["park"].subject),
        "SUPERVISOR_NOT_ELIGIBLE": link(people["choi"].subject),
        "SUPERVISOR_END_DATE": link(people["jung"].subject, today().isoformat()),
    }
    suspended = link(people["oh"].subject)
    for code, body in checks.items():
        res = await client.put(
            API + f"/users/{park['userRef']}", headers=BROWSER, json=body
        )
        assert res.status_code == 422 and res.json()["error"]["code"] == code, code
    res = await client.put(
        API + f"/users/{park['userRef']}", headers=BROWSER, json=suspended
    )
    assert res.json()["error"]["code"] == "SUPERVISOR_NOT_ELIGIBLE"
    far = link(people["kim"].subject, (today() + timedelta(days=366)).isoformat())
    res = await client.put(API + f"/users/{park['userRef']}", headers=BROWSER, json=far)
    assert res.json()["error"]["code"] == "SUPERVISOR_END_DATE"

    specialist = await put(client, park["userRef"], change(park, position="SPECIALIST"))
    assert specialist["http"] == 200
    assert specialist["supervisorList"] == []
    assert len(await audit(db_session, "SUPERVISOR_ENDED")) == 2

    staff = await client.get(API + "/staff", headers=BROWSER)
    names = [s["name"] for s in staff.json()["staff"]]
    assert "오의료" not in names and "최지원" not in names and "김의료" in names


async def test_guards_self_conflict_last_manager_and_settings(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    people = await roster(db_session)
    me = await manager(client, db_session)
    mine = await detail(client, me.subject)
    assert mine["self"] is True
    own = await client.put(
        API + f"/users/{me.subject}", headers=BROWSER, json=change(mine, opsRoles=[])
    )
    assert own.status_code == 403
    assert own.json()["error"]["code"] == "SELF_PERMISSION_CHANGE"

    other = await make(db_session, "admin09", "한관리", ops=["account_manager"])
    first = await detail(client, other.subject)
    # 운영 역할은 02.04 에서 사유와 함께 바꾼다(Q-08)
    moved = await put(client, other.subject, change(first, opsRoles=["operator"]))
    assert moved["http"] == 422 and moved["error"]["code"] == "OPS_ROLES_ELSEWHERE"
    stale = change(first, opsRoles=["account_manager"])
    ok = await put(client, other.subject, stale)
    assert ok["http"] == 200 and ok["opsRoles"] == ["account_manager"]
    again = await client.put(
        API + f"/users/{other.subject}", headers=BROWSER, json=stale
    )
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "VERSION_CONFLICT"

    kim = await detail(client, people["kim"].subject)
    assert kim["status"] == "ACTIVE"
    dual = await client.put(
        API + f"/users/{kim['userRef']}",
        headers=BROWSER,
        json=change(kim, scopes={"dualConsole": True, "deptIntakeView": False}),
    )
    assert dual.status_code == 422
    dept = await client.put(
        API + f"/users/{kim['userRef']}",
        headers=BROWSER,
        json=change(kim, scopes={"dualConsole": False, "deptIntakeView": True}),
    )
    assert dept.status_code == 422
    # 부서 공유는 v1.0 에서 뺐다(요청 R-09). 설정 값이 있어도 켤 수 없다
    await setting(db_session, hospital.DEPT_INTAKE_VIEW, True)
    still = await client.put(
        API + f"/users/{kim['userRef']}",
        headers=BROWSER,
        json=change(kim, scopes={"dualConsole": False, "deptIntakeView": True}),
    )
    assert still.status_code == 422


async def clinical_try(client: AsyncClient, login_id: str, password: str) -> Response:
    return await client.post(
        HOST + "/api/v1/clinician/auth/login",
        headers=BROWSER,
        json={"loginId": login_id, "password": password},
    )


def body(version: int, reason: str | None = "본인 요청(전화 확인)") -> dict:
    data: dict = {"expectedVersion": version, "requestId": str(uuid4())}
    if reason is not None:
        data["reason"] = reason
    return data


async def test_unlock_after_five_failed_logins(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-AC-02c: 5회 연속 실패로 잠긴 계정을 [잠금 해제]하면 바로 로그인된다.
    잠기지 않은 계정에는 [잠금 해제]가 비활성이고 API 는 409 NOT_LOCKED"""
    people = await roster(db_session)
    me = await manager(client, db_session)
    kim = await detail(client, people["kim"].subject)
    assert kim["status"] == "ACTIVE"
    assert kim["security"] == {
        "unlock": {"enabled": False, "reason": "NOT_LOCKED"},
        "reissue": {"enabled": True, "reason": None},
    }
    early = await client.post(
        API + f"/users/{kim['userRef']}/unlock", headers=BROWSER, json=body(1)
    )
    assert early.status_code == 409 and early.json()["error"]["code"] == "NOT_LOCKED"

    for _ in range(5):
        assert (await clinical_try(client, "10231", "wrong synthetic")).status_code
    assert (await clinical_try(client, "10231", PW)).status_code == 423
    kim = await detail(client, people["kim"].subject)
    assert kim["status"] == "LOCKED" and kim["statusText"] == "잠김"
    assert kim["security"]["unlock"] == {"enabled": True, "reason": None}
    no_reason = await client.post(
        API + f"/users/{kim['userRef']}/unlock",
        headers=BROWSER,
        json=body(kim["version"], None),
    )
    assert no_reason.status_code == 422
    unlocked = await client.post(
        API + f"/users/{kim['userRef']}/unlock",
        headers=BROWSER,
        json=body(kim["version"]),
    )
    assert unlocked.status_code == 200 and unlocked.json()["status"] == "ACTIVE"
    assert (await clinical_try(client, "10231", PW)).status_code == 200
    [event] = await audit(db_session, "ACCOUNT_UNLOCKED")
    assert event["reason"] == "본인 요청(전화 확인)" and event["requestId"]

    # 자기 계정에는 쓸 수 없다. 운영 역할 계정은 병원 복구 절차(Q-09)
    mine = await detail(client, me.subject)
    assert mine["security"]["unlock"]["reason"] == "SELF"
    assert mine["security"]["reissue"]["reason"] == "SELF"
    self_reissue = await client.post(
        API + f"/users/{me.subject}/reissue", headers=BROWSER, json=body(1)
    )
    assert self_reissue.status_code == 403
    assert self_reissue.json()["error"]["code"] == "SELF_ACTION_NOT_ALLOWED"
    ops = await make(db_session, "ops07", "구운영", ops=["operator"])
    refused = await client.post(
        API + f"/users/{ops.subject}/unlock", headers=BROWSER, json=body(1)
    )
    assert refused.status_code == 403


async def test_lock_releases_itself_after_the_lock_minutes(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-SES-06: 5회 연속 실패면 '잠김', 30분 뒤 자동 해제"""
    people = await roster(db_session)
    await manager(client, db_session)
    for _ in range(5):
        await clinical_try(client, "10231", "wrong synthetic")
    row = await db_session.scalar(
        select(LocalAccount).where(LocalAccount.subject == people["kim"].subject)
    )
    assert row and row.hold_until
    await db_session.refresh(row)
    held = row.hold_until.replace(tzinfo=row.hold_until.tzinfo or UTC)
    left = held - datetime.now(UTC)
    assert timedelta(minutes=29) < left <= timedelta(minutes=30)
    assert (await detail(client, row.subject))["status"] == "LOCKED"
    row.hold_until = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()
    assert (await detail(client, row.subject))["status"] == "ACTIVE"
    assert (await clinical_try(client, "10231", PW)).status_code == 200


async def test_reissue_ends_sessions_and_keeps_the_value_out_of_records(
    client: AsyncClient, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """TEST-ADM-AC-02d: 다시 발급 뒤 이전 비밀번호로 로그인할 수 없고 열린 세션이
    끝난다. 새 임시 비밀번호로 로그인하면 비밀번호 변경 화면. 값은 감사 기록, 주소,
    서버 로그에 없다"""
    caplog.set_level(logging.DEBUG)
    people = await roster(db_session)
    await manager(client, db_session)
    await clinical_login(client, "10231")
    reference = accounts.reference(people["kim"])
    assert await db_session.scalar(
        select(ClinicalSession.token_hash).where(ClinicalSession.subject == reference)
    )
    kim = await detail(client, people["kim"].subject)
    reissued = await client.post(
        API + f"/users/{kim['userRef']}/reissue",
        headers=BROWSER,
        json=body(kim["version"], "임시 비밀번호 기한 지남"),
    )
    assert reissued.status_code == 200, reissued.text
    assert reissued.headers["cache-control"] == "no-store"
    data = reissued.json()
    secret = data["tempSecret"]
    assert len(secret) == 12 and not set(secret) & set("0O1lI")
    assert data["status"] == "PASSWORD_CHANGE_REQUIRED"
    until = datetime.fromisoformat(data["tempSecretExpiresAt"])
    assert timedelta(hours=71) < until - datetime.now(UTC) <= timedelta(hours=72)
    assert not await db_session.scalar(
        select(ClinicalSession.token_hash).where(ClinicalSession.subject == reference)
    )
    after = await detail(client, kim["userRef"])
    assert after["status"] == "PASSWORD_CHANGE_REQUIRED"
    assert after["statusText"] == "비밀번호 변경 필요"
    assert (await clinical_try(client, "10231", PW)).status_code == 401
    fresh = await clinical_try(client, "10231", secret)
    assert fresh.status_code == 200 and fresh.json()["passwordChangeRequired"]

    [reissue] = await audit(db_session, "TEMP_PASSWORD_REISSUED")
    assert reissue["reason"] == "임시 비밀번호 기한 지남" and reissue["hours"] == 72
    [revoked] = await audit(db_session, "SESSION_REVOKED")
    assert revoked["cause"] == "TEMP_PASSWORD_REISSUED" and revoked["count"] >= 1
    records = [r.detail for r in await db_session.scalars(select(AuditEvent))]
    assert all(secret not in str(r) for r in records)
    assert secret not in str(reissued.request.url)
    assert secret not in caplog.text
    stored = await db_session.scalar(
        select(LocalAccount.password_hash).where(
            LocalAccount.subject == people["kim"].subject
        )
    )
    assert stored and secret not in stored
    # 닫은 뒤에는 어떤 화면과 API 로도 다시 볼 수 없다(TEST-ACCOUNT-03)
    listed = await client.get(API + "/users", headers=BROWSER)
    shown = await client.get(API + f"/users/{kim['userRef']}", headers=BROWSER)
    assert secret not in listed.text and secret not in shown.text

    oh = await detail(client, people["oh"].subject)
    assert oh["security"]["reissue"] == {"enabled": False, "reason": "SUSPENDED"}
    stopped = await client.post(
        API + f"/users/{oh['userRef']}/reissue",
        headers=BROWSER,
        json=body(oh["version"]),
    )
    assert stopped.status_code == 409


async def test_expired_temporary_password_status(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """02.01 '임시 비밀번호 기한 지남'(72시간 안에 바꾸지 않음, Warning)"""
    await manager(client, db_session)
    row = await make(
        db_session,
        "10777",
        "한의료",
        role="clinician",
        position="SPECIALIST",
        dept="내과",
        state="temporary",
    )
    row.initial_until = datetime.now(UTC) + timedelta(hours=1)
    await db_session.commit()
    assert (await detail(client, row.subject))["status"] == "PASSWORD_CHANGE_REQUIRED"
    row.initial_until = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()
    late = await detail(client, row.subject)
    assert late["status"] == "TEMP_PASSWORD_EXPIRED"
    assert late["statusText"] == "임시 비밀번호 기한 지남"
    assert late["statusTone"] == "warning"
    assert late["security"]["reissue"]["enabled"] is True


# ---------------------------------------------------------------- 02.05


def new_user(login_id: str, **fields: object) -> dict:
    return {
        "loginId": login_id,
        "name": "합성사용자",
        "role": "clinician",
        "dept": "내과",
        "clinicalRank": "SPECIALIST",
        "validUntil": (today() + timedelta(days=90)).isoformat(),
        "requestId": str(uuid4()),
        **fields,
    }


async def test_create_account_and_first_login(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ACCOUNT-01: 발급과 최초 로그인, 비밀값은 응답에 한 번만"""
    await manager(client, db_session)
    form = (await client.get(API + "/user-form", headers=BROWSER)).json()
    assert "내과" in form["departments"] and form["dualRoleConsole"] is False
    body = new_user("ops.new_01", role="ops", opsRoles=["operator"], dept=None)
    body["clinicalRank"] = None
    created = await client.post(API + "/users", headers=BROWSER, json=body)
    assert created.status_code == 201, created.text
    data = created.json()
    secret = data["tempSecret"]
    assert len(secret) == 12 and data["tempSecretExpiresAt"]
    assert data["folder"] is None and data["needsSupervisor"] is False
    assert created.headers["cache-control"] == "no-store"
    assert secret not in str(created.request.url)
    events = [r.detail for r in await db_session.scalars(select(AuditEvent))]
    assert any(e and e.get("event") == "USER_CREATED" for e in events)
    assert all(secret not in str(e) for e in events)

    # 첫 로그인은 의료진 02.01a 화면 A 로 간다(00.03, TEST-ADM-AUTH-01)
    first = await login(client, "ops.new_01", secret)
    assert first.json() == {
        "next": "/mediup/password/first?from=console",
        "passwordChangeRequired": True,
    }


async def test_create_account_rules(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ACCOUNT-01: 권한 없는 발급, 중복 제출, 다른 병원 조회 거부"""
    await manager(client, db_session)
    resident = new_user("20999", clinicalRank="RESIDENT")
    first = await client.post(API + "/users", headers=BROWSER, json=resident)
    assert first.status_code == 201 and first.json()["needsSupervisor"] is True
    replay = await client.post(API + "/users", headers=BROWSER, json=resident)
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "REQUEST_REPLAYED"
    assert "tempSecret" not in replay.text
    taken = await client.post(API + "/users", headers=BROWSER, json=new_user("20999"))
    assert taken.status_code == 409
    assert taken.json()["error"]["message"] == "이미 쓰는 아이디입니다."
    for bad in ("ab", "kim sp", "김의료", "a/b"):
        res = await client.post(API + "/users", headers=BROWSER, json=new_user(bad))
        assert res.status_code == 422, bad
        assert res.json()["error"]["code"] == "LOGIN_ID_FORMAT"
    dual = await client.post(
        API + "/users", headers=BROWSER, json=new_user("dual01", opsRoles=["operator"])
    )
    assert dual.status_code == 422
    assert dual.json()["error"]["code"] == "DUAL_ROLE_DISABLED"
    no_dept = await client.post(
        API + "/users",
        headers=BROWSER,
        json=new_user("nodept", role="support", dept=None),
    )
    assert no_dept.json()["error"]["code"] == "DEPT_REQUIRED"
    no_rank = await client.post(
        API + "/users", headers=BROWSER, json=new_user("norank", clinicalRank=None)
    )
    assert no_rank.json()["error"]["code"] == "POSITION_REQUIRED"
    # 02.05 유효기간은 필수: 비우거나 빼면 계정을 만들지 않는다
    endless = new_user("endless", validUntil=None)
    without = {k: v for k, v in endless.items() if k != "validUntil"}
    for body in (endless, without):
        res = await client.post(API + "/users", headers=BROWSER, json=body)
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "VALIDITY_REQUIRED"
    too_long = await client.post(
        API + "/users",
        headers=BROWSER,
        json=new_user(
            "validity", validUntil=(today() + timedelta(days=400)).isoformat()
        ),
    )
    assert too_long.status_code == 422
    bounded = await client.post(
        API + "/users",
        headers=BROWSER,
        json=new_user(
            "validity", validUntil=(today() + timedelta(days=90)).isoformat()
        ),
    )
    assert bounded.status_code == 201

    other = await make(
        db_session, "20999", "다른병원", role="clinician", tenant="other"
    )
    listed = await users(client)
    assert "다른병원" not in [u["name"] for u in listed["users"]]
    hidden = await client.get(API + f"/users/{other.subject}", headers=BROWSER)
    assert hidden.status_code == 404

    await make(db_session, "ops01", "박운영", ops=["operator"])
    assert (await login(client, "ops01")).status_code == 200
    refused = await client.post(API + "/users", headers=BROWSER, json=new_user("x123"))
    assert refused.status_code == 403
    assert refused.json()["error"]["details"] == {"reason": "ROLE_REQUIRED"}


async def test_install_creates_only_the_first_account_manager(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    from app import console_admin

    secret = await console_admin.create_manager(
        db_session, "hospital", "admin01", "이운영", "의료정보팀"
    )
    events = [r.detail for r in await db_session.scalars(select(AuditEvent))]
    assert all(secret not in str(e) for e in events)
    first = await login(client, "admin01", secret)
    assert first.json()["passwordChangeRequired"] is True
    try:
        await console_admin.create_manager(
            db_session, "hospital", "admin02", "둘째", None
        )
    except console_admin.Refused:
        pass
    else:
        raise AssertionError("두 번째 초기 관리자를 만들었다")


async def test_page_lists_the_screens_this_account_cannot_open(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """화면은 data-closed 의 주소로 링크를 그리지 않는다. 막는 것은 서버다"""
    await manager(client, db_session)
    page = await client.get(HOST + "/console/accounts")
    assert page.status_code == 200
    closed = page.text.split('data-closed="', 1)[1].split('"', 1)[0].split()
    assert "/console/accounts" not in closed and "/console/jobs" in closed
    assert (await client.get(HOST + "/console/jobs")).status_code == 403


async def test_crumbs_to_closed_screens_are_plain_text(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """07.02 를 연 정책관리자(승인자)는 07.01 로 가는 경로 줄 링크를 받지 않는다"""
    await make(db_session, "policy09", "합성정책", ops=["policy_manager"])
    assert (await login(client, "policy09")).status_code == 200
    page = await client.get(HOST + "/console/system/restore")
    assert page.status_code == 200
    assert 'href="/console/system/backups' not in page.text
