"""ADM 02.04 운영 역할과 권한 범위 (TEST-ADM-ROLE-01)"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.routers import console_accounts, console_roles, console_sessions
from app.services.console import settings as hospital
from tests.console.conftest import API, BROWSER, HOST, login, make, manager, setting


async def audit(db: AsyncSession, event: str) -> list[dict]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [r.detail for r in rows if r.detail and r.detail.get("event") == event]


async def roles_of(client: AsyncClient, ref: str) -> dict:
    res = await client.get(API + f"/roles/users/{ref}", headers=BROWSER)
    assert res.status_code == 200, res.text
    return res.json()


def change(user: dict, ops: list[str], extras: list[str] | None = None) -> dict:
    return {
        "opsRoles": ops,
        "extraPermissions": extras or [],
        "reason": "합성 시험: 업무 분담 변경",
        "expectedVersion": user["version"],
        "requestId": str(uuid4()),
    }


async def put(client: AsyncClient, ref: str, body: dict) -> dict:
    res = await client.put(API + f"/roles/users/{ref}", headers=BROWSER, json=body)
    return {**res.json(), "http": res.status_code}


async def test_operator_permission_never_reaches_patient_data(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-ADM-ROLE-01: 운영 권한만으로 원문, 요약, 대화 API 접근 거부"""
    await make(
        db_session,
        "ops01",
        "박운영",
        ops=["operator", "account_manager", "policy_manager", "system_admin"],
    )
    await make(db_session, "sec01", "한보안", ops=["security_officer"])
    case = "c_" + uuid4().hex
    for login_id in ("ops01", "sec01"):
        assert (await login(client, login_id)).status_code == 200
        for path in (
            "/api/v1/cases",
            f"/api/v1/cases/{case}",
            f"/api/v1/cases/{case}/documents",
            f"/api/v1/cases/{case}/patient",
            f"/api/v1/cases/{case}/record-questions",
            "/api/v1/clinical-account",
        ):
            res = await client.get(HOST + path, headers=BROWSER)
            assert res.status_code in (401, 403), (login_id, path, res.status_code)
        refused = await client.post(
            HOST + "/api/v1/clinician/auth/login",
            headers=BROWSER,
            json={"loginId": login_id, "password": "x" * 12},
        )
        assert refused.status_code != 200
    # 운영콘솔 API 에는 환자 원본 · 요약 · 대화를 여는 경로가 없다
    console = [
        route.path
        for module in (console_accounts, console_roles, console_sessions)
        for route in module.router.routes
        if isinstance(route, APIRoute)
    ]
    assert console and all(p.startswith("/api/v1/console") for p in console)
    for word in ("patient", "document", "summary", "question", "chat", "file"):
        assert not [p for p in console if word in p], word


async def test_security_officer_reads_definitions_only(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    target = await make(db_session, "ops02", "최운영", ops=["operator"])
    await make(db_session, "sec01", "한보안", ops=["security_officer"])
    assert (await login(client, "sec01")).status_code == 200
    res = await client.get(API + "/roles", headers=BROWSER)
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    body = res.json()
    assert body["canEdit"] is False
    assert {r["key"]: r["menus"] for r in body["roles"]}["account_manager"] == [
        "overview",
        "accounts",
        "settings",
    ]
    assert {e["key"]: e["base"] for e in body["extras"]}["audit_export"] == (
        "security_officer"
    )
    page = await client.get(HOST + "/console/roles")
    assert page.status_code == 200 and 'data-screen="roles"' in page.text
    assert 'href="/console/roles"' in page.text
    for method, path in (
        ("GET", f"/roles/users/{target.subject}"),
        ("PUT", f"/roles/users/{target.subject}"),
    ):
        refused = await client.request(
            method, API + path, headers=BROWSER, json={} if method == "PUT" else None
        )
        assert refused.status_code == 403
        assert refused.json()["error"]["details"] == {"reason": "ROLE_REQUIRED"}


async def test_account_manager_assigns_roles_with_a_reason(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    target = await make(db_session, "ops02", "최운영", ops=["operator"])
    await manager(client, db_session)
    page = await client.get(HOST + "/console/roles")
    assert page.status_code == 200 and 'aria-current="page"' in page.text
    user = await roles_of(client, target.subject)
    assert user["opsRoles"] == ["operator"] and user["extraPermissions"] == []

    needs = await put(client, target.subject, change(user, ["operator"], ["restore"]))
    assert needs["http"] == 422 and needs["error"]["code"] == "EXTRA_NEEDS_ROLE"
    same = await put(client, target.subject, change(user, ["operator"]))
    assert same["http"] == 422 and same["error"]["code"] == "NO_CHANGE"
    empty = await put(client, target.subject, change(user, []))
    assert empty["error"]["code"] == "OPS_ROLE_REQUIRED"

    saved = await put(
        client,
        target.subject,
        change(user, ["operator", "policy_manager"], ["reprocess", "delete_run"]),
    )
    assert saved["http"] == 200 and saved["warning"] is False
    assert saved["opsRoles"] == ["operator", "policy_manager"]
    assigned = await audit(db_session, "ROLE_ASSIGNED")
    assert [a["role"] for a in assigned] == ["policy_manager"]
    assert assigned[0]["reason"] == "합성 시험: 업무 분담 변경"
    assert assigned[0]["opsBefore"] == ["operator"]
    granted = await audit(db_session, "EXTRA_PERMISSION_GRANTED")
    assert sorted(g["permission"] for g in granted) == ["delete_run", "reprocess"]

    stale = await put(client, target.subject, change(user, ["operator"]))
    assert stale["http"] == 409 and stale["error"]["code"] == "VERSION_CONFLICT"

    warned = await put(
        client,
        target.subject,
        change(saved, ["operator", "security_officer"], ["reprocess"]),
    )
    assert warned["http"] == 200 and warned["warning"] is True
    revoked = await audit(db_session, "ROLE_REVOKED")
    assert [r["role"] for r in revoked] == ["policy_manager"]
    assert [
        r["permission"] for r in await audit(db_session, "EXTRA_PERMISSION_REVOKED")
    ] == ["delete_run"]
    # 다음 요청부터 새 역할로 메뉴를 거른다
    assert (await login(client, "ops02")).status_code == 200
    session = (await client.get(API + "/session", headers=BROWSER)).json()
    assert "audit" in [m["key"] for m in session["menu"]]


async def test_role_change_guards(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    keeper = await make(db_session, "admin02", "최운영", ops=["account_manager"])
    doctor = await make(
        db_session, "10231", "김의료", role="clinician", position="SPECIALIST"
    )
    me = await manager(client, db_session)
    own = await put(client, me.subject, change(await roles_of(client, me.subject), []))
    assert own["http"] == 403 and own["error"]["code"] == "SELF_PERMISSION_CHANGE"

    from app.routers import console_roles

    target = await roles_of(client, keeper.subject)
    with patch.object(console_roles, "other_managers", AsyncMock(return_value=0)):
        last = await put(client, keeper.subject, change(target, ["security_officer"]))
    assert last["http"] == 409 and last["error"]["code"] == "LAST_ACCOUNT_MANAGER"
    moved = await put(client, keeper.subject, change(target, ["security_officer"]))
    assert moved["http"] == 200 and moved["opsRoles"] == ["security_officer"]

    clinical = await roles_of(client, doctor.subject)
    assert clinical["dualAllowed"] is False
    off = await put(client, doctor.subject, change(clinical, ["operator"]))
    assert off["http"] == 422 and off["error"]["code"] == "DUAL_ROLE_DISABLED"
    await setting(db_session, hospital.DUAL_ROLE_CONSOLE, True)
    on = await put(client, doctor.subject, change(clinical, ["operator"]))
    assert on["http"] == 200 and on["opsRoles"] == ["operator"]
